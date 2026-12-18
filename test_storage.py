import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from codex_relay import storage
from test_relay import record


class ProjectStorage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.project = self.root / "workspace"
        self.project.mkdir()
        for thread in ("first", "second"):
            source = self.root / (thread + ".jsonl")
            source.write_text(json.dumps(dict(type="session_meta", payload=dict(id=thread)))
                              + "\n" + record(thread + " private"), encoding="utf8")

    def cli(self, *args, thread="first", success=True):
        result = subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("relay.py").resolve()),
                                 *args], cwd=self.project, encoding="utf8", capture_output=True,
                                env=dict(os.environ, CODEX_THREAD_ID=thread))
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return result.stdout

    def test_chats_and_explicit_continuation(self):
        self.cli("ingest", self.root/"first.jsonl")
        self.cli("ingest", self.root/"second.jsonl")
        self.assertEqual("", self.cli("search", "second"))
        self.assertEqual("", self.cli("search", "first", thread="second"))
        self.assertIn("first private", self.cli("search", "private"))
        self.cli("--task", "first", "ingest", self.root/"second.jsonl", thread="second")
        self.assertIn("second private", self.cli("search", "second"))

    def test_no_global_fallback(self):
        self.cli("ingest", self.root/"first.jsonl")
        self.cli("list", thread="", success=False)
        self.cli("--project", self.root, "list", success=False)
        self.assertFalse((self.root/".codex-relay").exists())
        self.assertIn("first", self.cli("--task", "first", "search", "first", thread=""))

    def test_legacy(self):
        db = self.root/"original.db"
        self.cli(db, "ingest", self.root/"first.jsonl")
        self.assertIn("first", self.cli(db, "search", "private"))
        self.assertFalse((self.project/".codex-relay").exists())

    def test_bad_paths(self):
        for name in ("../escape", "..", "/abs", "x/y", "a\\b", "", "con"):
            with self.assertRaises(ValueError):
                storage.database_path(self.project, name, create=True)
        self.assertFalse((self.project/".codex-relay").exists())

    def test_symlink(self):
        try:
            (self.project/".codex-relay").symlink_to(self.root, target_is_directory=True)
        except OSError:
            self.skipTest("symlink creation unavailable")
        self.cli("ingest", self.root/"first.jsonl", success=False)
        self.assertFalse((self.root/"tasks").exists())

    @unittest.skipUnless(shutil.which("git"), "Git unavailable")
    def test_git_ignores_private_data(self):
        self.cli("ingest", self.root/"first.jsonl")
        folder = self.project/".codex-relay/tasks/first"
        for name in ["proposal.json", "HANDOFF.md"]:
            (folder/name).touch()
        subprocess.run(["git", "init", "-q"], cwd=self.project, check=True)
        self.assertEqual(b"", subprocess.check_output(["git", "status", "--porcelain",
                                                      "--untracked-files=all"], cwd=self.project))
