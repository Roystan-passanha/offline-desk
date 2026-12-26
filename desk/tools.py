"""Tools the model can call. Everything works inside one workspace folder.

Read-only tools run straight away. Tools that change files or run commands
are marked needs_approval and only run after the person clicks Approve.
Nothing here deletes files.
"""
from __future__ import annotations

import ast
import fnmatch
import json
import operator
import os
import shutil
import subprocess
from pathlib import Path

MAX_READ = 12000      # characters returned to the model per read
MAX_LIST = 300        # files per listing
TEXT_EXT = {".txt", ".md", ".csv", ".tsv", ".json", ".py", ".js", ".html", ".css", ".xml",
            ".yml", ".yaml", ".log", ".ini", ".cfg", ".sql", ".sh", ".rtf"}


class ToolError(Exception):
    """A problem the model should see and can fix (bad path, missing file)."""


class Workspace:
    def __init__(self, root: str | os.PathLike):
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, rel: str = ".") -> Path:
        rel = (rel or ".").strip()
        p = Path(rel).expanduser()
        p = (p if p.is_absolute() else self.root / p).resolve()
        if p != self.root and self.root not in p.parents:
            raise ToolError(f"'{rel}' is outside the workspace folder ({self.root}). Use a path inside it.")
        return p

    def rel(self, p: Path) -> str:
        r = str(p.relative_to(self.root))
        return "." if r == "." else r


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


# ------------------------------------------------------------------ read-only

def list_files(ws: Workspace, path: str = ".", pattern: str = "*", recursive: bool = False) -> str:
    base = ws.path(path)
    if not base.exists():
        raise ToolError(f"'{path}' does not exist.")
    if base.is_file():
        return f"{ws.rel(base)} ({_size(base.stat().st_size)})"
    items = base.rglob("*") if recursive else base.iterdir()
    rows = []
    for p in sorted(items, key=lambda x: (not x.is_dir(), str(x).lower())):
        if any(part.startswith(".") for part in p.relative_to(ws.root).parts):
            continue
        if not fnmatch.fnmatch(p.name.lower(), (pattern or "*").lower()) and not p.is_dir():
            continue
        if p.is_dir():
            if pattern in ("", "*"):
                rows.append(f"[folder] {ws.rel(p)}/")
        else:
            rows.append(f"{ws.rel(p)} ({_size(p.stat().st_size)})")
        if len(rows) >= MAX_LIST:
            rows.append(f"... more files not shown (limit {MAX_LIST}).")
            break
    return "\n".join(rows) if rows else "No matching files."


def _read_pdf(p: Path) -> str:
    from pypdf import PdfReader
    reader = PdfReader(str(p))
    out = []
    for i, page in enumerate(reader.pages, 1):
        out.append(f"--- page {i} ---\n{page.extract_text() or ''}")
        if sum(len(x) for x in out) > MAX_READ:
            break
    text = "\n".join(out)
    if not text.strip() or all(not x.split("---", 2)[-1].strip() for x in out):
        return f"(PDF with {len(reader.pages)} pages but no text layer. It may be a scan.)"
    return f"PDF, {len(reader.pages)} pages.\n" + text


def _read_docx(p: Path) -> str:
    import docx
    d = docx.Document(str(p))
    parts = [para.text for para in d.paragraphs if para.text.strip()]
    for t, table in enumerate(d.tables, 1):
        parts.append(f"--- table {t} ---")
        for row in table.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    return "\n".join(parts) or "(empty document)"


def _read_xlsx(p: Path, max_rows: int = 60) -> str:
    import openpyxl
    wb = openpyxl.load_workbook(str(p), read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        out.append(f"--- sheet '{ws.title}': {len(rows)} rows ---")
        for row in rows[:max_rows]:
            out.append(" | ".join("" if v is None else str(v) for v in row))
        if len(rows) > max_rows:
            out.append(f"... {len(rows) - max_rows} more rows")
    wb.close()
    return "\n".join(out)


def read_file(ws: Workspace, path: str) -> str:
    p = ws.path(path)
    if not p.exists():
        raise ToolError(f"'{path}' does not exist. Use list_files to see what is there.")
    if p.is_dir():
        raise ToolError(f"'{path}' is a folder. Use list_files.")
    ext = p.suffix.lower()
    try:
        if ext == ".pdf":
            text = _read_pdf(p)
        elif ext == ".docx":
            text = _read_docx(p)
        elif ext in (".xlsx", ".xlsm"):
            text = _read_xlsx(p)
        elif ext in TEXT_EXT or ext == "":
            text = p.read_text(encoding="utf-8", errors="replace")
        else:
            raise ToolError(f"Can't read '{ext}' files. Readable: PDF, Word (.docx), Excel (.xlsx) and text files.")
    except ImportError as e:
        raise ToolError(f"Missing library for {ext} files ({e.name}). Run the setup again.")
    if len(text) > MAX_READ:
        text = text[:MAX_READ] + f"\n... (cut at {MAX_READ} characters of {len(text)})"
    return text


def search_files(ws: Workspace, query: str, path: str = ".") -> str:
    if not (query or "").strip():
        raise ToolError("Give some words to search for.")
    q = query.lower()
    base = ws.path(path)
    hits = []
    for p in base.rglob("*"):
        if not p.is_file() or any(part.startswith(".") for part in p.relative_to(ws.root).parts):
            continue
        if p.suffix.lower() not in TEXT_EXT | {".pdf", ".docx", ".xlsx"}:
            continue
        if q in p.name.lower():
            hits.append(f"{ws.rel(p)}: (name matches)")
        try:
            text = read_file(ws, ws.rel(p)) if p.suffix.lower() in {".pdf", ".docx", ".xlsx"} else p.read_text(encoding="utf-8", errors="replace")
        except ToolError:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if q in line.lower():
                hits.append(f"{ws.rel(p)}:{n}: {line.strip()[:160]}")
                if len(hits) >= 60:
                    return "\n".join(hits) + "\n... more matches not shown."
    return "\n".join(hits) if hits else f"No files mention '{query}'."


_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.Mod: operator.mod, ast.FloorDiv: operator.floordiv,
        ast.USub: operator.neg, ast.UAdd: operator.pos}


def calculate(ws: Workspace, expression: str) -> str:
    """Exact arithmetic so the model doesn't guess numbers."""
    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            if isinstance(n.op, ast.Pow) and abs(ev(n.right)) > 100:
                raise ToolError("Power too large.")
            return _OPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.operand))
        raise ToolError("Only numbers and + - * / % ** ( ) are allowed.")
    expr = (expression or "").replace(",", "").replace("x", "*").replace("×", "*").replace("÷", "/")
    try:
        result = ev(ast.parse(expr, mode="eval"))
    except SyntaxError:
        raise ToolError(f"Can't work out '{expression}'.")
    except ZeroDivisionError:
        raise ToolError("Division by zero.")
    if isinstance(result, float):
        result = round(result, 10)
        if result.is_integer():
            result = int(result)
    return f"{expression} = {result}"


# --------------------------------------------------------- needs approval

def write_file(ws: Workspace, path: str, content: str, overwrite: bool = False) -> str:
    p = ws.path(path)
    if p.exists() and not overwrite:
        raise ToolError(f"'{path}' already exists. Pick a new name, or set overwrite to true if the person asked to replace it.")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content or "", encoding="utf-8")
    return f"Saved {ws.rel(p)} ({_size(p.stat().st_size)})."


def make_excel(ws: Workspace, path: str, headers: list, rows: list, sheet: str = "Sheet1") -> str:
    import openpyxl
    from openpyxl.styles import Font
    p = ws.path(path)
    if p.suffix.lower() != ".xlsx":
        p = p.with_suffix(".xlsx")
    if p.exists():
        raise ToolError(f"'{ws.rel(p)}' already exists. Pick a new name.")
    if not isinstance(headers, list) or not headers:
        raise ToolError("headers must be a list of column names.")
    wb = openpyxl.Workbook()
    sh = wb.active
    sh.title = (sheet or "Sheet1")[:31]
    sh.append([str(h) for h in headers])
    for c in sh[1]:
        c.font = Font(bold=True)
    for r in rows or []:
        if not isinstance(r, list):
            raise ToolError("Each row must be a list of values.")
        sh.append([_num(v) for v in r])
    for i, h in enumerate(headers, 1):
        width = max([len(str(h))] + [len(str(r[i - 1])) for r in rows or [] if len(r) >= i])
        sh.column_dimensions[openpyxl.utils.get_column_letter(i)].width = min(max(10, width + 2), 60)
    sh.freeze_panes = "A2"
    p.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(p))
    return f"Saved {ws.rel(p)} with {len(rows or [])} rows and {len(headers)} columns."


def _num(v):
    if isinstance(v, str):
        s = v.replace(",", "").strip()
        try:
            return int(s) if s.lstrip("-").isdigit() else float(s)
        except ValueError:
            return v
    return v


def move_file(ws: Workspace, source: str, destination: str) -> str:
    s = ws.path(source)
    d = ws.path(destination)
    if not s.exists():
        raise ToolError(f"'{source}' does not exist.")
    if d.is_dir():
        d = d / s.name
    if d.exists():
        raise ToolError(f"'{ws.rel(d)}' already exists. Nothing was moved.")
    d.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(s), str(d))
    return f"Moved {ws.rel(s)} to {ws.rel(d)}."


def make_folder(ws: Workspace, path: str) -> str:
    p = ws.path(path)
    p.mkdir(parents=True, exist_ok=True)
    return f"Folder ready: {ws.rel(p)}/"


def run_command(ws: Workspace, command: str, timeout: int = 60) -> str:
    if not (command or "").strip():
        raise ToolError("Give a command to run.")
    try:
        r = subprocess.run(command, shell=True, cwd=str(ws.root), capture_output=True, text=True,
                           timeout=min(int(timeout or 60), 300))
    except subprocess.TimeoutExpired:
        raise ToolError(f"The command took longer than {timeout} seconds and was stopped.")
    out = (r.stdout or "") + (("\n[stderr]\n" + r.stderr) if r.stderr else "")
    if len(out) > 8000:
        out = out[:8000] + "\n... (output cut)"
    return f"Exit code {r.returncode}\n{out.strip() or '(no output)'}"


# ------------------------------------------------------------- registry

def _schema(name, desc, props, required=()):
    return {"type": "function", "function": {"name": name, "description": desc,
            "parameters": {"type": "object", "properties": props, "required": list(required)}}}


S = {"type": "string"}
TOOLS = {
    "list_files": (list_files, False, _schema("list_files", "List files and folders in the workspace.", {
        "path": {**S, "description": "Folder inside the workspace, '.' for the top"},
        "pattern": {**S, "description": "Optional name filter like '*.pdf'"},
        "recursive": {"type": "boolean", "description": "Include sub-folders"}})),
    "read_file": (read_file, False, _schema("read_file", "Read a file: PDF, Word (.docx), Excel (.xlsx) or text.", {
        "path": {**S, "description": "File path inside the workspace"}}, ["path"])),
    "search_files": (search_files, False, _schema("search_files", "Find files that mention some words.", {
        "query": S, "path": {**S, "description": "Folder to search, '.' for all"}}, ["query"])),
    "calculate": (calculate, False, _schema("calculate", "Work out arithmetic exactly, e.g. '1250*1.05'. Use it for every sum.", {
        "expression": S}, ["expression"])),
    "write_file": (write_file, True, _schema("write_file", "Save a text file (notes, emails, CSV, scripts).", {
        "path": S, "content": S, "overwrite": {"type": "boolean", "description": "Replace an existing file. Only if asked."}}, ["path", "content"])),
    "make_excel": (make_excel, True, _schema("make_excel", "Create an Excel .xlsx file from column headers and rows.", {
        "path": S, "headers": {"type": "array", "items": S},
        "rows": {"type": "array", "items": {"type": "array", "items": {}}},
        "sheet": S}, ["path", "headers", "rows"])),
    "move_file": (move_file, True, _schema("move_file", "Move or rename a file inside the workspace.", {
        "source": S, "destination": S}, ["source", "destination"])),
    "make_folder": (make_folder, True, _schema("make_folder", "Create a folder in the workspace.", {"path": S}, ["path"])),
    "run_command": (run_command, True, _schema("run_command", "Run a terminal command in the workspace folder (macOS/Linux shell).", {
        "command": S, "timeout": {"type": "integer", "description": "Seconds, default 60"}}, ["command"])),
}


def schemas():
    return [t[2] for t in TOOLS.values()]


def needs_approval(name: str) -> bool:
    return name in TOOLS and TOOLS[name][1]


def call(ws: Workspace, name: str, args) -> str:
    if name not in TOOLS:
        raise ToolError(f"There is no tool called '{name}'. Tools: {', '.join(TOOLS)}.")
    if isinstance(args, str):
        try:
            args = json.loads(args or "{}")
        except json.JSONDecodeError:
            raise ToolError("Tool arguments were not valid JSON.")
    fn = TOOLS[name][0]
    try:
        return fn(ws, **(args or {}))
    except TypeError as e:
        raise ToolError(f"Wrong arguments for {name}: {e}")
