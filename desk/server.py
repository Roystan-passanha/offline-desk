"""Local web server for Offline Desk. Listens on 127.0.0.1 only.

Run:  python -m desk.server [--workspace ~/OfflineDesk] [--model qwen3:8b] [--port 8765] [--open]
"""
from __future__ import annotations

import argparse
import json
import platform
import queue
import secrets
import subprocess
import threading
import urllib.parse
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__
from . import tools as T
from .agent import Agent, OllamaError, list_models

UI = Path(__file__).with_name("ui") / "index.html"
MAX_UPLOAD = 50 * 1024 * 1024


class State:
    def __init__(self, ws, model, host):
        self.ws = ws
        self.model = model
        self.host = host
        self.token = secrets.token_urlsafe(24)
        self.pending = {}   # approval id -> [threading.Event, bool]
        self.stops = set()  # chat ids asked to stop
        self.lock = threading.Lock()


def make_handler(st: State):
    class H(BaseHTTPRequestHandler):
        server_version = "OfflineDesk/" + __version__

        def log_message(self, fmt, *args):  # quiet
            pass

        # ---- helpers
        def _json(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _authed(self):
            # Only our own page knows the token, so other websites can't drive the desk.
            if self.headers.get("X-Desk-Token") != st.token:
                self._json(403, {"error": "Missing or wrong token. Reload the page."})
                return False
            return True

        def _body(self, limit=2 * 1024 * 1024):
            n = int(self.headers.get("Content-Length") or 0)
            if n > limit:
                raise ValueError("too large")
            return self.rfile.read(n)

        # ---- routes
        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            if url.path in ("/", "/index.html"):
                html = UI.read_text(encoding="utf-8").replace("__DESK_TOKEN__", st.token)
                body = html.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data:")
                self.end_headers()
                self.wfile.write(body)
                return
            if not self._authed():
                return
            if url.path == "/api/status":
                models = list_models(st.host)
                self._json(200, {"ollama": models is not None, "models": models or [], "model": st.model,
                                 "workspace": str(st.ws.root), "version": __version__,
                                 "system": platform.system()})
            elif url.path == "/api/files":
                try:
                    self._json(200, {"text": T.list_files(st.ws, ".", "*", False)})
                except T.ToolError as e:
                    self._json(200, {"text": str(e)})
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self):
            url = urllib.parse.urlparse(self.path)
            if not self._authed():
                return
            try:
                if url.path == "/api/chat":
                    return self._chat()
                if url.path == "/api/approve":
                    d = json.loads(self._body() or b"{}")
                    with st.lock:
                        p = st.pending.get(d.get("id"))
                    if not p:
                        return self._json(404, {"error": "That request is no longer waiting."})
                    p[1] = bool(d.get("ok"))
                    p[0].set()
                    return self._json(200, {"ok": True})
                if url.path == "/api/stop":
                    d = json.loads(self._body() or b"{}")
                    st.stops.add(d.get("chat"))
                    with st.lock:  # a stop also answers any waiting approval with no
                        for p in st.pending.values():
                            p[0].set()
                    return self._json(200, {"ok": True})
                if url.path == "/api/model":
                    d = json.loads(self._body() or b"{}")
                    st.model = str(d.get("model") or st.model)
                    return self._json(200, {"model": st.model})
                if url.path == "/api/upload":
                    q = urllib.parse.parse_qs(url.query)
                    name = Path(q.get("name", ["file"])[0]).name or "file"
                    data = self._body(MAX_UPLOAD)
                    dest = st.ws.path("uploads") / name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    stem, suf, i = dest.stem, dest.suffix, 1
                    while dest.exists():
                        dest = dest.with_name(f"{stem} ({i}){suf}")
                        i += 1
                    dest.write_bytes(data)
                    return self._json(200, {"path": st.ws.rel(dest)})
                if url.path == "/api/reveal":
                    opener = {"Darwin": "open", "Windows": "explorer"}.get(platform.system(), "xdg-open")
                    subprocess.Popen([opener, str(st.ws.root)])
                    return self._json(200, {"ok": True})
                self._json(404, {"error": "not found"})
            except ValueError:
                self._json(400, {"error": "Bad request or file too large (limit 50 MB)."})

        def _chat(self):
            d = json.loads(self._body() or b"{}")
            history = [m for m in d.get("messages", []) if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)]
            chat_id = d.get("chat") or uuid.uuid4().hex
            st.stops.discard(chat_id)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            events: queue.Queue = queue.Queue()

            def emit(ev):
                events.put(ev)

            def approve(name, args):
                aid = uuid.uuid4().hex
                done = threading.Event()
                with st.lock:
                    st.pending[aid] = [done, False]
                emit({"type": "approval", "id": aid, "name": name, "args": args})
                done.wait(timeout=600)
                with st.lock:
                    ok = st.pending.pop(aid, [None, False])[1]
                return ok and chat_id not in st.stops

            agent = Agent(st.ws, d.get("model") or st.model, st.host, approve=approve, emit=emit,
                          stopped=lambda: chat_id in st.stops)

            def work():
                try:
                    agent.run(history[-30:])
                except OllamaError as e:
                    emit({"type": "error", "text": str(e)})
                except Exception as e:
                    emit({"type": "error", "text": f"{type(e).__name__}: {e}"})
                finally:
                    events.put(None)

            threading.Thread(target=work, daemon=True).start()
            while True:
                ev = events.get()
                if ev is None:
                    break
                try:
                    self.wfile.write((json.dumps(ev) + "\n").encode())
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    st.stops.add(chat_id)
                    break
            st.stops.discard(chat_id)

    return H


def main(argv=None):
    ap = argparse.ArgumentParser(description="Offline Desk: a local AI assistant using Ollama.")
    ap.add_argument("--workspace", default="~/OfflineDesk", help="Folder the assistant can see (default ~/OfflineDesk)")
    ap.add_argument("--model", default="qwen3:8b", help="Ollama model name (default qwen3:8b)")
    ap.add_argument("--ollama", default="http://127.0.0.1:11434", help="Ollama address")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--open", action="store_true", help="Open the browser")
    a = ap.parse_args(argv)
    st = State(T.Workspace(a.workspace), a.model, a.ollama)
    models = list_models(a.ollama)
    if models and a.model not in models:
        st.model = models[0]
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(st))
    url = f"http://127.0.0.1:{a.port}/"
    print(f"Offline Desk {__version__}")
    print(f"  Workspace: {st.ws.root}")
    print(f"  Ollama:    {'connected, ' + str(len(models)) + ' model(s)' if models is not None else 'not running - open the Ollama app'}")
    print(f"  Open:      {url}")
    print("  Stop with Ctrl+C")
    if a.open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
