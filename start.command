#!/bin/bash
# Double-click on a Mac (or run: bash start.command) to start Offline Desk.
cd "$(dirname "$0")" || exit 1

if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 is needed. macOS will now offer to install the developer tools (includes Python)."
  xcode-select --install
  exit 1
fi

if [ ! -x .venv/bin/python ]; then
  echo "First run: setting up (needs internet once)..."
  python3 -m venv .venv || exit 1
  .venv/bin/pip install -q --upgrade pip
  .venv/bin/pip install -q -r requirements.txt || { echo "Setup failed. Check the internet connection and run again."; rm -rf .venv; exit 1; }
fi

if ! curl -s -m 2 http://127.0.0.1:11434/api/tags >/dev/null; then
  if [ -d /Applications/Ollama.app ]; then
    echo "Starting Ollama..."
    open -a Ollama
    for i in $(seq 1 20); do curl -s -m 1 http://127.0.0.1:11434/api/tags >/dev/null && break; sleep 1; done
  else
    echo "Ollama is not installed. Download it from https://ollama.com/download, then run this again."
    exit 1
  fi
fi

if ! curl -s http://127.0.0.1:11434/api/tags | grep -q '"name"'; then
  echo "No model installed yet. Downloading qwen3:8b (about 5 GB, needs internet once)..."
  ollama pull qwen3:8b || { echo "Download failed. Run: ollama pull qwen3:8b"; exit 1; }
fi

exec .venv/bin/python -m desk.server --open "$@"
