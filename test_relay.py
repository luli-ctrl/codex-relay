import json
import tempfile
import unittest
from pathlib import Path
from relay import connect, ingest, search


def record(body, role="user"):
    return json.dumps(dict(type="response_item", payload=dict(type="message", role=role,
        content=[dict(type="input_text", text=body)]))) + "\n"


class TestRelay(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "demo.jsonl"
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        self.file.write_text('{"type":"session_meta","payload":{"id":"test"}}\n'
            + record("不要加开关，检查 Save_Foo.php") + record("开关", "assistant")
            + record("开关", "developer"), encoding="utf8")

    def test_search(self):
        self.assertEqual(ingest(self.db, self.file), 2)
        for q in ["开关", "不要 开关", "关", "save_foo.php", "加开关"]:
            self.assertEqual(len(list(search(self.db, q, "user"))), 1)
        self.assertFalse(list(search(self.db, "开关加开")))

    def test_resume(self):
        ingest(self.db, self.file)
        self.assertEqual(ingest(self.db, self.file), 0)
        with self.file.open("a") as f:
            f.write(record("纠正")[:-1])
        self.assertEqual(ingest(self.db, self.file), 0)
        with self.file.open("a") as f:
            f.write("\n")
        self.assertEqual(ingest(self.db, self.file), 1)
        self.file.write_bytes(self.file.read_bytes().replace(b"Foo", b"Bar"))
        with self.assertRaises(ValueError):
            ingest(self.db, self.file)
