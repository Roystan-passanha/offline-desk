"""The agent loop: send the chat to the local model, run any tools it asks
for, send the results back, repeat until it gives a plain answer."""
from __future__ import annotations

import datetime as dt
import json
import platform
import re
import urllib.error
import urllib.request

from . import tools as T

MAX_STEPS = 10


def system_prompt(ws: T.Workspace) -> str:
    return f"""You are Offline Desk, an assistant running fully offline on the user's own computer.
Today is {dt.date.today():%A %d %B %Y}. The computer runs {platform.system()}.
You can only see files inside the workspace folder: {ws.root}
Rules:
- Use tools to look at files before answering questions about them. Never invent file contents.
- Use the calculate tool for any arithmetic, including totals, VAT and percentages.
- Tools that save, move or run things ask the user to approve first. Say briefly what you are about to do.
- You have no internet. If a question needs live information (news, prices, weather), say you can't check it offline.
- Keep answers short and plain. Use bullet points for lists. No emojis."""


class OllamaError(Exception):
    pass


class Agent:
    def __init__(self, ws: T.Workspace, model: str, host: str = "http://127.0.0.1:11434",
                 approve=None, emit=None, stopped=None, timeout: int = 600):
        self.ws = ws
        self.model = model
        self.host = host.rstrip("/")
        self.approve = approve or (lambda name, args: False)
        self.emit = emit or (lambda ev: None)
        self.stopped = stopped or (lambda: False)
        self.timeout = timeout
        self.use_tools = True

    # -- talking to Ollama ------------------------------------------------

    def _post(self, payload):
        req = urllib.request.Request(self.host + "/api/chat", data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            return urllib.request.urlopen(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            try:
                body = json.loads(body).get("error", body)
            except ValueError:
                pass
            raise OllamaError(body)
        except urllib.error.URLError:
            raise OllamaError("Can't reach Ollama. Open the Ollama app and try again.")

    def _ask(self, messages):
        """One streamed model call. Returns (content, tool_calls)."""
        payload = {"model": self.model, "messages": messages, "stream": True,
                   "options": {"temperature": 0.3, "num_ctx": 8192}}
        if self.use_tools:
            payload["tools"] = T.schemas()
        try:
            resp = self._post(payload)
        except OllamaError as e:
            if self.use_tools and "does not support tools" in str(e):
                self.use_tools = False
                self.emit({"type": "notice", "text": f"{self.model} can't use tools, so it will only chat. Pick a model with tool support to work with files."})
                return self._ask(messages)
            raise
        content, calls, hidden = "", [], False
        with resp:
            for line in resp:
                if self.stopped():
                    break
                if not line.strip():
                    continue
                chunk = json.loads(line)
                if chunk.get("error"):
                    raise OllamaError(chunk["error"])
                msg = chunk.get("message") or {}
                calls.extend(msg.get("tool_calls") or [])
                piece = msg.get("content") or ""
                if piece:
                    content += piece
                    # hide <think> blocks some models write
                    shown, hidden = _visible(piece, hidden)
                    if shown:
                        self.emit({"type": "delta", "text": shown})
                if chunk.get("done"):
                    break
        return _strip_think(content), calls

    # -- the loop ---------------------------------------------------------

    def run(self, history):
        """history: list of {"role": "user"|"assistant", "content": str}. Returns the final answer."""
        messages = [{"role": "system", "content": system_prompt(self.ws)}] + list(history)
        for step in range(MAX_STEPS):
            if self.stopped():
                self.emit({"type": "stopped"})
                return ""
            content, calls = self._ask(messages)
            if not calls:
                self.emit({"type": "done", "text": content})
                return content
            messages.append({"role": "assistant", "content": content, "tool_calls": calls})
            for c in calls:
                fn = c.get("function") or {}
                name = fn.get("name", "")
                args = fn.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {}
                result = self._run_tool(name, args)
                messages.append({"role": "tool", "content": result, "tool_name": name})
                if self.stopped():
                    self.emit({"type": "stopped"})
                    return ""
        text = "I stopped after 10 steps. Try a smaller request."
        self.emit({"type": "done", "text": text})
        return text

    def _run_tool(self, name, args):
        ev = {"type": "tool", "name": name, "args": args}
        if T.needs_approval(name):
            self.emit({**ev, "status": "asking"})
            if not self.approve(name, args):
                self.emit({**ev, "status": "denied"})
                return "The user said no. Do not try this again; ask what they want instead."
        self.emit({**ev, "status": "running"})
        try:
            result = T.call(self.ws, name, args)
            self.emit({**ev, "status": "ok", "result": result[:4000]})
            return result
        except T.ToolError as e:
            self.emit({**ev, "status": "error", "result": str(e)})
            return f"Error: {e}"
        except Exception as e:  # keep the chat alive on surprises
            self.emit({**ev, "status": "error", "result": f"{type(e).__name__}: {e}"})
            return f"Error: {type(e).__name__}: {e}"


def _strip_think(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    text = re.sub(r"<think>.*$", "", text, flags=re.S)
    return text.strip()


def _visible(piece: str, hidden: bool):
    """Return the part of a streamed piece outside <think> tags, and the new state."""
    out = ""
    while piece:
        if hidden:
            end = piece.find("</think>")
            if end < 0:
                return out, True
            piece = piece[end + 8:]
            hidden = False
        else:
            start = piece.find("<think>")
            if start < 0:
                return out + piece, False
            out += piece[:start]
            piece = piece[start + 7:]
            hidden = True
    return out, hidden


def list_models(host: str = "http://127.0.0.1:11434"):
    try:
        with urllib.request.urlopen(host.rstrip("/") + "/api/tags", timeout=3) as r:
            data = json.load(r)
        return [m["name"] for m in data.get("models", [])]
    except Exception:
        return None
