# Offline Desk

A private AI assistant that runs fully offline on your own computer. It reads your PDFs, Word and Excel files, writes files, builds spreadsheets and runs commands. Nothing leaves the machine.

It uses [Ollama](https://ollama.com) to run an open model locally (default `qwen3:8b`) and adds a chat window and a set of tools on top.

## What it can do

- Answer questions about files in its workspace folder: PDF, Word (.docx), Excel (.xlsx), CSV and text.
- Search across those files for a word or number.
- Do exact arithmetic (totals, VAT, percentages) with a calculator tool, so the model doesn't guess numbers.
- Write text files: notes, emails, CSVs, scripts.
- Create Excel files with headers and rows.
- Move and rename files, and create folders.
- Run terminal commands in the workspace.
- Take files you drag into the window and add them to the workspace.

Anything that saves, moves or runs something shows an approval card first. Nothing is done until you click Approve. There is no delete tool.

## What it can't do

- No internet: no web search, news, prices or weather.
- A model that fits on a laptop is far smaller than cloud models. Expect slower, simpler answers, and check its work on anything important.
- It only sees the workspace folder (default `~/OfflineDesk`). Commands you approve run in that folder, so read them before approving.

## Set up on a Mac (once, needs internet)

1. Install Ollama from https://ollama.com/download and open it.
2. Download this repo (Code > Download ZIP) and unzip it.
3. Open Terminal in the unzipped folder and run:

   ```
   bash start.command
   ```

   The first run creates a Python environment, installs three libraries and downloads the model (about 5 GB). After that it works with Wi-Fi off. Later you can double-click `start.command` (right-click > Open the first time if macOS warns).

The chat opens at http://127.0.0.1:8765. Stop it with Ctrl+C in Terminal.

### Which model

Pick one with tool support from the Ollama library. With 16 GB of memory, an 8B model such as `qwen3:8b` is a fair balance of speed and quality. With 8 GB use a smaller one (around 4B); with 32 GB or more you can try a larger one. Install another with `ollama pull <name>` and choose it in the sidebar. Models without tool support still chat but can't touch files.

### Options

```
python -m desk.server --workspace ~/Documents/Work --model qwen3:8b --port 8765 --open
```

## How it works

```
browser (desk/ui/index.html)
   │  chat + approvals, streamed as JSON lines
   ▼
desk/server.py   local web server on 127.0.0.1 only
   │
desk/agent.py    loop: ask model → run tools it asks for → send results back → repeat
   │                                   │
Ollama (local model)            desk/tools.py  file, Excel, calculator and command tools,
                                               locked to the workspace folder
```

- Plain Python standard library for the server and agent. `pypdf`, `python-docx` and `openpyxl` read and write documents.
- The page gets a random token at start-up, and every API call needs it, so other websites open in the browser can't drive the desk.
- Paths are checked so tools can't reach outside the workspace.
- `<think>` sections that some models write are hidden from the chat.

## Tests

```
pip install -r requirements.txt reportlab
python -m unittest discover -s tests -v
```

The tests use a small fake Ollama server (`tests/mock_ollama.py`), so they run without a model.

## Licence

MIT
