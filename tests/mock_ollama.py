"""A tiny fake Ollama server for tests. It follows a script instead of a model."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def plan(messages):
    last = messages[-1]
    user = next(m["content"] for m in reversed(messages) if m["role"] == "user").lower()
    if last["role"] == "tool":
        name = last.get("tool_name")
        if name == "write_file" and "said no" in last["content"]:
            return {"content": "Okay, I did not save it."}
        return {"content": f"<think>hidden</think>Done. The {name} tool said:\n- " + last["content"].splitlines()[0]}
    if "files" in user:
        return {"tool_calls": [{"function": {"name": "list_files", "arguments": {"path": "."}}}]}
    if "note" in user:
        return {"content": "I'll save that.", "tool_calls": [{"function": {"name": "write_file", "arguments": {"path": "note.txt", "content": "Call the supplier"}}}]}
    if "vat" in user:
        return {"tool_calls": [{"function": {"name": "calculate", "arguments": {"expression": "12480*1.05"}}}]}
    if "escape" in user:
        return {"tool_calls": [{"function": {"name": "read_file", "arguments": {"path": "../../etc/passwd"}}}]}
    return {"content": "Hello from the mock model."}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        body = json.dumps({"models": [{"name": "mock:latest"}, {"name": "qwen3:8b"}]}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def do_POST(self):
        d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(d)
        if d.get("model") == "notools" and d.get("tools"):
            body = json.dumps({"error": "registry.ollama.ai/library/notools does not support tools"}).encode()
            self.send_response(400); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
        p = plan(d["messages"])
        self.send_response(200); self.send_header("Content-Type", "application/x-ndjson"); self.end_headers()
        text = p.get("content", "")
        for i in range(0, len(text), 7):
            self.wfile.write((json.dumps({"message": {"role": "assistant", "content": text[i:i + 7]}, "done": False}) + "\n").encode())
        self.wfile.write((json.dumps({"message": {"role": "assistant", "content": "", "tool_calls": p.get("tool_calls", [])}, "done": True}) + "\n").encode())


def start(port=0):
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    srv.calls = []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


if __name__ == "__main__":
    import sys
    s = start(int(sys.argv[1]) if len(sys.argv) > 1 else 11999)
    print("mock ollama on", s.server_port)
    threading.Event().wait()
