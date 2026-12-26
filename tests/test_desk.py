import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from desk import tools as T
from desk.agent import Agent, _visible, _strip_think
import mock_ollama


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = T.Workspace(self.tmp.name)
        (self.ws.root / "notes.txt").write_text("Supplier: Gulf Pumps\nInvoice 4411 due Friday\n")
        (self.ws.root / "sub").mkdir()
        (self.ws.root / "sub" / "a.csv").write_text("name,amount\nA,10\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_paths_cannot_leave_the_workspace(self):
        for bad in ("../x.txt", "/etc/passwd", "sub/../../x", "~/x"):
            with self.assertRaises(T.ToolError):
                self.ws.path(bad)
        self.assertEqual(self.ws.path("sub/a.csv"), self.ws.root / "sub" / "a.csv")

    def test_list_read_search(self):
        out = T.list_files(self.ws)
        self.assertIn("[folder] sub/", out)
        self.assertIn("notes.txt", out)
        self.assertIn("sub/a.csv", T.list_files(self.ws, ".", "*.csv", True))
        self.assertIn("Gulf Pumps", T.read_file(self.ws, "notes.txt"))
        self.assertIn("notes.txt:2", T.search_files(self.ws, "invoice"))
        with self.assertRaises(T.ToolError):
            T.read_file(self.ws, "missing.pdf")

    def test_office_files(self):
        import docx, openpyxl
        from reportlab.pdfgen import canvas
        d = docx.Document(); d.add_paragraph("Quote for MV Ocean Star"); t = d.add_table(rows=1, cols=2); t.cell(0, 0).text = "Pump"; t.cell(0, 1).text = "4500"
        d.save(self.ws.root / "q.docx")
        self.assertIn("Pump | 4500", T.read_file(self.ws, "q.docx"))
        wb = openpyxl.Workbook(); wb.active.append(["Item", "Qty"]); wb.active.append(["Valve", 3]); wb.save(self.ws.root / "s.xlsx")
        self.assertIn("Valve | 3", T.read_file(self.ws, "s.xlsx"))
        c = canvas.Canvas(str(self.ws.root / "p.pdf")); c.drawString(72, 720, "Delivery note 7781"); c.save()
        self.assertIn("Delivery note 7781", T.read_file(self.ws, "p.pdf"))
        self.assertIn("p.pdf", T.search_files(self.ws, "7781"))

    def test_calculate(self):
        self.assertEqual(T.calculate(self.ws, "12,480 * 1.05"), "12,480 * 1.05 = 13104")
        self.assertIn("= 0.3", T.calculate(self.ws, "0.1+0.2"))
        for bad in ("__import__('os')", "2**1000", "1/0"):
            with self.assertRaises(T.ToolError):
                T.calculate(self.ws, bad)

    def test_writing_tools(self):
        self.assertIn("Saved", T.write_file(self.ws, "out/email.txt", "Hi"))
        with self.assertRaises(T.ToolError):
            T.write_file(self.ws, "out/email.txt", "again")
        T.make_excel(self.ws, "out/list", ["Name", "Amount"], [["A", "1,200"], ["B", 300]])
        import openpyxl
        sh = openpyxl.load_workbook(self.ws.root / "out" / "list.xlsx").active
        self.assertEqual(sh["B2"].value, 1200)
        self.assertIn("Moved", T.move_file(self.ws, "notes.txt", "sub"))
        self.assertTrue((self.ws.root / "sub" / "notes.txt").exists())
        self.assertIn("Exit code 0", T.run_command(self.ws, "ls sub"))
        self.assertTrue(T.needs_approval("run_command") and not T.needs_approval("read_file"))

    def test_think_tags_hidden(self):
        self.assertEqual(_strip_think("<think>x</think>Answer"), "Answer")
        shown, h = _visible("Hi <thi", False)
        self.assertEqual(_visible("<think>a", False), ("", True))
        self.assertEqual(_visible("b</think>ok", True), ("ok", False))


class AgentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = mock_ollama.start()
        cls.host = f"http://127.0.0.1:{cls.srv.server_port}"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = T.Workspace(self.tmp.name)
        (self.ws.root / "report.txt").write_text("hello")
        self.events = []

    def tearDown(self):
        self.tmp.cleanup()

    def agent(self, approve=False, model="mock:latest"):
        return Agent(self.ws, model, self.host, approve=lambda n, a: approve, emit=self.events.append)

    def test_tool_loop(self):
        ans = self.agent().run([{"role": "user", "content": "What files do I have?"}])
        self.assertIn("report.txt", ans)
        self.assertNotIn("hidden", ans)
        kinds = [(e["type"], e.get("status")) for e in self.events]
        self.assertIn(("tool", "ok"), kinds)
        sent = self.srv.calls[-1]
        self.assertEqual(sent["messages"][0]["role"], "system")
        self.assertEqual(sent["messages"][-1]["role"], "tool")

    def test_approval_needed_to_write(self):
        ans = self.agent(approve=False).run([{"role": "user", "content": "save a note"}])
        self.assertFalse((self.ws.root / "note.txt").exists())
        self.assertIn("did not save", ans)
        self.events.clear()
        self.agent(approve=True).run([{"role": "user", "content": "save a note"}])
        self.assertEqual((self.ws.root / "note.txt").read_text(), "Call the supplier")

    def test_errors_go_back_to_the_model(self):
        ans = self.agent().run([{"role": "user", "content": "escape please"}])
        self.assertIn("outside the workspace", ans)

    def test_model_without_tools_falls_back_to_chat(self):
        ans = self.agent(model="notools").run([{"role": "user", "content": "hi"}])
        self.assertEqual(ans, "Hello from the mock model.")
        self.assertTrue(any(e["type"] == "notice" for e in self.events))

    def test_vat(self):
        ans = self.agent().run([{"role": "user", "content": "add vat to 12480"}])
        self.assertIn("13104", ans)


if __name__ == "__main__":
    unittest.main()
