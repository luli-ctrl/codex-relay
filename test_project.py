import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from codex_relay import project
from test_relay import record


class Lifecycle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.cwd = self.root / "my project"
        self.cwd.mkdir()
        self.hooks = self.cwd / ".codex/hooks.json"
        self.transcript = self.root / "sessions/2026/01/01/rollout-test-demo.jsonl"
        self.transcript.parent.mkdir(parents=True)
        meta = dict(type="session_meta", payload=dict(id="demo", cwd=str(self.cwd)))
        self.transcript.write_text(json.dumps(meta)+"\n"+record("用户需求"))
        self.event = dict(session_id="demo", cwd=str(self.cwd), hook_event_name="Stop",
                          transcript_path=str(self.transcript))
        self.env = dict(os.environ, CODEX_HOME=str(self.root), CODEX_THREAD_ID="demo")

    def cli(self, *args, success=True, cwd=None):
        p = subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("relay.py").resolve()),
                            *args], cwd=cwd or self.cwd, capture_output=True, encoding="utf8", env=self.env)
        self.assertEqual(p.returncode == 0, success, p.stderr)
        return p.stdout

    def run_event(self, **overrides):
        output = subprocess.run(self.command, shell=True, cwd=self.cwd, env=self.env,
                                input=json.dumps(dict(self.event, **overrides)), encoding="utf8",
                                capture_output=True, check=True)
        self.assertEqual(json.loads(output.stdout), {})
        self.assertEqual(output.stderr, "")

    def enable(self):
        self.cli("init")
        self.command = json.loads(self.hooks.read_text())["hooks"]["Stop"][0]["hooks"][0]["command"]

    def test_merge_and_disable(self):
        custom = {"hooks": [{"type":"command", "command":"echo test"}]}
        original = dict(description="keep me", hooks=dict(Stop=[custom], SessionStart=[custom]))
        self.hooks.parent.mkdir()
        self.hooks.write_text(json.dumps(original))
        first = self.cli("init")
        self.assertEqual(first, self.cli("init"))
        self.assertEqual(len(json.loads(self.hooks.read_text())["hooks"]["Stop"]), 2)
        self.assertEqual(json.loads(self.cli("disable"))["registered"], 0)
        self.assertEqual(json.loads(self.hooks.read_text()), original)
        self.assertEqual(self.cli("enable"), first)

    def test_hook_capture_and_cached_hook(self):
        self.enable()
        self.run_event()
        self.assertIn("用户需求", self.cli("search", "需求"))
        self.run_event()
        self.assertEqual(json.loads(self.cli("status"))["last_capture"]["added"], 0)
        self.cli("disable")
        with self.transcript.open("a") as f:
            f.write(record("工作完成", "assistant"))
        self.run_event()
        self.assertNotIn("工作完成", self.cli("search", "完成"))
        self.assertTrue(self.cli("search", "需求"))
        self.cli("enable")
        self.run_event()
        self.assertIn("工作完成", self.cli("search", "完成"))

    def test_skip_wrong_session_or_workspace(self):
        self.enable()
        self.run_event(transcript_path=None)
        self.assertEqual(json.loads(self.cli("status"))["last_capture"]["status"], "no_transcript")
        self.run_event(session_id="other")
        self.run_event(cwd=str(self.root))
        self.run_event(agent_id="child")
        self.assertFalse((self.cwd/".codex-relay/tasks").exists())

    def test_nearest_enabled_project(self):
        self.enable()
        nested = self.cwd / "child"
        nested.mkdir()
        self.assertEqual(project.locate(nested), self.cwd)
        self.cli("init", cwd=nested)
        self.assertEqual(project.locate(nested), nested)
        self.run_event(cwd=str(nested))
        self.assertFalse((self.cwd/".codex-relay/tasks").exists())

    def test_invalid_json_not_overwritten(self):
        self.hooks.parent.mkdir()
        self.hooks.write_text("not valid JSON")
        self.cli("init", success=False)
        self.assertEqual(self.hooks.read_text(), "not valid JSON")

    @unittest.skipIf(os.name == "nt", "POSIX executable fixture")
    def test_background_hook_subprocess(self):
        self.enable()
        # Simulate the Codex CLI offline, including the output-file protocol.
        fake = self.root/"codex"
        fake.write_text("#!/usr/bin/env python3\n"
                        "import sys, pathlib, os\n"
                        "assert os.environ.get('RELAY_WORKER') == '1'\n"
                        "assert '--ephemeral' in sys.argv and 'hooks' in sys.argv\n"
                        "out = pathlib.Path(sys.argv[sys.argv.index('-o')+1])\n"
                        "out.write_text('{\"operations\":[]}')\n")
        fake.chmod(0o700)
        self.env["PATH"] = os.pathsep.join([str(self.root),self.env["PATH"]])
        self.cli("auto", "on", "--min-chars", "1")
        self.run_event(hook_event_name="UserPromptSubmit")
        self.assertEqual(json.loads(self.cli("draft"))["state"], "idle")
        self.run_event()
        deadline = time.monotonic()+10
        while True:
            result = json.loads(self.cli("draft", "show"))
            if result["state"] != "running" or time.monotonic() > deadline:
                break
            time.sleep(.05)
        self.assertEqual(result["state"], "ready", result)
        self.assertTrue(result["automatic"])
        self.assertEqual(result["uncited_preview"], {"1": "用户需求"})
        self.assertEqual(result["reviewed"], 0)
        self.cli("auto", "off")

    def test_sync_without_hooks(self):
        self.assertEqual(self.cli("sync").strip(), "1")
        self.assertEqual(self.cli("sync").strip(), "0")
        self.assertFalse(self.hooks.exists())
        self.assertIn("用户需求", self.cli("search", "需求"))
