import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from codex_relay import handoff, project, storage
from codex_relay.cli import connect, coverage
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

    def test_auto_embed_requires_explicit_scope_and_stops_on_missing_key(self):
        self.env.pop("SILICONFLOW_API_KEY", None)
        self.enable()
        self.run_event()
        self.assertFalse(json.loads(self.cli("auto-embed"))["enabled"])
        self.cli("auto-embed", "on", "--role", "user", success=False)
        self.cli("auto-embed", "on", "--send", success=False)
        self.cli("--task", "demo", "auto-embed", "on", "--role", "all", "--send", success=False)
        self.cli("--database", "x", "auto-embed", "status", success=False)
        result = json.loads(self.cli("auto-embed", "on", "--role", "user", "--send"))
        self.assertTrue(result["enabled"])
        self.assertEqual(result["pending_messages"], 0)
        with self.transcript.open("a") as stream:
            stream.write(record("新需求"))
        self.run_event(hook_event_name="UserPromptSubmit")
        self.assertEqual(json.loads(self.cli("auto-embed"))["state"], "idle")
        self.run_event()
        for _ in range(20):
            status = json.loads(self.cli("auto-embed"))
            if status["state"] == "failed":
                break
            time.sleep(0.05)
        self.assertEqual(status["error"], "MissingKey")
        self.assertEqual(status["pending_messages"], 1)
        self.assertEqual(json.loads(self.cli("auto-embed", "retry"))["state"], "idle")
        self.assertFalse(json.loads(self.cli("auto-embed", "off"))["enabled"])
        self.assertIn("新需求", self.cli("search", "需求", "--role", "auto"))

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
        self.run_event(transcript_path=None, session_id="missing")
        self.assertEqual(json.loads(self.cli("status"))["last_capture"]["status"], "no_transcript")
        self.run_event(session_id="other")
        self.run_event(cwd=str(self.root))
        self.run_event(agent_id="child")
        self.assertFalse((self.cwd/".codex-relay/tasks").exists())

    def test_hook_without_path_uses_exact_unique_session(self):
        self.enable()
        self.run_event(transcript_path=None)
        self.assertIn("用户需求", self.cli("search", "需求"))
        status = json.loads(self.cli("status"))["last_capture"]
        self.assertEqual((status["source"], status["added"]), ("session_id", 1))
        self.transcript.with_name("rollout-duplicate-demo.jsonl").write_bytes(self.transcript.read_bytes())
        self.run_event(transcript_path=None)
        self.assertEqual(json.loads(self.cli("status"))["last_capture"]["status"], "no_transcript")
        self.cli("snapshot", success=False)

    def test_coverage_does_not_create_or_modify_index(self):
        self.enable()
        path = storage.database_path(self.cwd, "demo")
        with patch.dict(os.environ, self.env):
            first = coverage(self.cwd)
            self.assertEqual(first["missing_user_messages"], 1)
            self.assertFalse(path.exists())
            self.cli("sync")
            before = path.read_bytes()
            self.assertEqual(coverage(self.cwd)["state"], "current")
            with self.transcript.open("a") as f:
                f.write(record("仅本机留存")+record("了解", "assistant"))
            result = coverage(self.cwd)
            self.assertEqual(result, dict(state="behind", missing=2, missing_user_messages=1,
                                          pending_review=1, partial_line=False))
            self.assertNotIn("仅本机留存", str(result))
            self.assertEqual(before, path.read_bytes())
            self.transcript.write_text(self.transcript.read_text().replace("demo", "wrong"))
            self.assertEqual(coverage(self.cwd)["state"], "unavailable")
            self.assertEqual(before, path.read_bytes())

    def reviewed(self):
        self.enable()
        self.cli("sync")
        db = connect(storage.database_path(self.cwd, "demo"))
        try:
            op = dict(action="ADD", key="goal", kind="goal", value="用户需求",
                      source="1", quote="用户需求")
            handoff.apply(db, handoff.propose(db, lambda _: [op]))
        finally:
            db.close()

    def test_snapshot_catches_missed_correction_before_export(self):
        self.reviewed()
        with self.transcript.open("a") as f:
            f.write(record("改为本地存储"))
        status = json.loads(self.cli("draft", "status"))
        self.assertEqual(status["pending"], 0)
        self.assertEqual(status["current_chat"]["missing_user_messages"], 1)
        self.cli("snapshot", success=False)
        self.assertIn("改为本地存储", self.cli("search", "本地存储"))
        self.assertEqual(json.loads(self.cli("draft", "status"))["pending"], 1)
        self.assertEqual(self.cli("sync").strip(), "0")
        self.assertFalse(list((self.cwd/".codex-relay/tasks/demo").glob("handoff-*.md")))

    def test_snapshot_checks_rewritten_prefix_and_disabled_mode(self):
        self.reviewed()
        self.transcript.write_text(self.transcript.read_text().replace("input_text", "output_text"))
        self.cli("snapshot", success=False)
        with patch.dict(os.environ, self.env):
            self.assertEqual(coverage(self.cwd)["state"], "unavailable")
        self.cli("disable")
        self.assertIn("用户需求", self.cli("handoff"))

    def test_snapshot_after_resume_checks_new_chat_only(self):
        self.reviewed()
        full = self.cli("snapshot").strip()
        self.env["CODEX_THREAD_ID"] = "next"
        self.cli("resume", full)
        path = self.transcript.with_name("rollout-new-next.jsonl")
        meta = dict(type="session_meta", payload=dict(id="next", cwd=str(self.cwd)))
        path.write_text(json.dumps(meta)+"\n"+record("新窗口修改需求"))
        self.cli("snapshot", success=False)
        self.assertIn("新窗口修改需求", self.cli("--task", "demo", "search", "新窗口"))
        self.assertFalse(storage.database_path(self.cwd, "next").exists())
        self.env["CODEX_THREAD_ID"] = "demo"
        self.cli("snapshot", success=False)

    def test_followup_sync_does_not_reactivate_a_chat(self):
        self.reviewed()
        full = self.cli("snapshot").strip()
        self.env["CODEX_THREAD_ID"] = "next"
        self.cli("resume", full)
        self.env["CODEX_THREAD_ID"] = "demo"
        with self.transcript.open("a") as f:
            f.write(record("交接后补充要求"))
        gap = json.loads(self.cli("gaps"))
        self.assertFalse(gap["ok"])
        self.assertEqual(gap["chats"][-1]["missing_user_messages"],1)
        self.assertEqual(self.cli("sync").strip(),"1")
        self.assertEqual(self.cli("--task","demo","sync").strip(),"0")
        self.cli("--task","other","sync",success=False)
        hit = json.loads(self.cli("search","补充要求"))
        self.assertTrue(hit["followup"])
        self.cli("include-followups",str(hit["followup_id"]),success=False)
        self.cli("snapshot",success=False)
        self.assertEqual(json.loads(self.cli("transfer","--status"))["state"],"handed_off")
        self.env["CODEX_THREAD_ID"] = "next"
        self.assertIsNone(json.loads(self.cli("pending")))
        result = json.loads(self.cli("include-followups",str(hit["followup_id"])))
        self.assertEqual(result,dict(queued=1,pending=1))
        self.assertIn("交接后补充要求",self.cli("pending"))

    def test_incomplete_tail_blocks_export_until_complete(self):
        self.reviewed()
        with self.transcript.open("a") as f:
            f.write(record("未写完")[:-1])
        with patch.dict(os.environ, self.env):
            self.assertEqual(coverage(self.cwd)["state"], "incomplete")
        self.cli("snapshot", success=False)
        self.cli("handoff", success=False)
        self.assertFalse(self.cli("search", "未写完"))
        with self.transcript.open("a") as f:
            f.write("\n")
        self.cli("handoff", success=False)
        self.assertIn("未写完", self.cli("search", "未写完"))

    def test_explicit_task_export_never_ingests_other_chat(self):
        self.reviewed()
        self.assertTrue(Path(self.cli("snapshot").strip()).is_file())
        self.env["CODEX_THREAD_ID"] = "unrelated"
        self.assertIn("用户需求", self.cli("--task", "demo", "handoff"))
        self.assertFalse(storage.database_path(self.cwd, "unrelated").exists())

    def test_nested_transcript_does_not_leak_to_parent(self):
        self.enable()
        nested = self.cwd / "nested"
        nested.mkdir()
        self.cli("init", cwd=nested)
        header, body = self.transcript.read_text().split("\n", 1)
        meta = json.loads(header)
        meta["payload"]["cwd"] = str(nested)
        self.transcript.write_text(json.dumps(meta) + "\n" + body)
        self.assertEqual(json.loads(self.transcript.read_text().splitlines()[0])["payload"]["cwd"], str(nested))
        self.run_event(transcript_path=None)
        self.assertEqual(json.loads(self.cli("status"))["last_capture"]["status"], "source_mismatch")
        self.cli("sync", success=False)
        self.cli("snapshot", success=False)
        self.assertFalse(storage.database_path(self.cwd, "demo").exists())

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

    @unittest.skipIf(os.name == "nt", "POSIX executable fixture")
    def test_auto_apply_stop_to_handoff(self):
        self.enable()
        fake = self.root/"codex"
        fake.write_text("""#!/usr/bin/env python3
import sys, pathlib, json
payload = json.loads(sys.stdin.read().split("数据如下：\\n", 1)[1])
msg = payload["messages"][0]
action = "UPDATE" if payload["current"] else "ADD"
op = dict(action=action, key="storage", source=msg["id"], kind="decision",
          quote=msg["text"], value=msg["text"])
pathlib.Path(sys.argv[sys.argv.index("-o")+1]).write_text(json.dumps(dict(operations=[op])))
""")
        fake.chmod(0o700)
        self.env["PATH"] = os.pathsep.join([str(self.root), self.env["PATH"]])
        self.transcript.write_text(self.transcript.read_text().splitlines()[0]+"\n")
        self.cli("sync")
        self.cli("auto-apply", "on", success=False)
        self.cli("auto", "on", "--on-change")
        self.cli("--task", "demo", "auto-apply", "on", success=False)
        self.assertTrue(json.loads(self.cli("auto-apply", "on"))["enabled"])
        for n, text in enumerate(("存储方案采用文件", "存储方案改用数据库", "可以"), 1):
            with self.transcript.open("a") as f:
                f.write(record(text))
            self.run_event(hook_event_name="UserPromptSubmit")
            self.assertTrue(json.loads(self.cli("draft", "audit"))["trigger"])
            self.run_event()
            deadline = time.monotonic()+8
            while True:
                info = json.loads(self.cli("draft", "show"))
                if info["state"] != "running" or time.monotonic() > deadline:
                    break
                time.sleep(.05)
            if n < 3:
                self.assertEqual(info["reviewed"], n, info)
                self.assertEqual(json.loads(self.cli("list"))[0]["value"], text)
                self.assertIn(text, self.cli("handoff"))
        self.assertEqual(info["state"], "ready")
        self.assertIn("confirmation", info["review"]["changes"][0]["issues"])
        self.assertEqual(json.loads(self.cli("auto-apply"))["applied_batches"], 2)
        self.assertEqual(json.loads(self.cli("list"))[0]["value"], "存储方案改用数据库")
        self.cli("snapshot", success=False)
        self.assertFalse(json.loads(self.cli("auto-apply", "off"))["enabled"])

    def test_cli_desktop_handoff(self):
        self.reviewed()
        self.assertEqual(json.loads(self.cli("transfer", "--status"))["state"], "idle")
        self.cli("--task", "demo", "transfer", success=False)
        self.cli("--database", "x", "transfer", success=False)
        result = json.loads(self.cli("transfer"))
        self.assertEqual(result["state"], "ready")
        self.assertEqual(json.loads(self.cli("transfer", "--status"))["state"], "issued")
        self.assertTrue(json.loads(self.cli("transfer", "--cancel"))["revoked"])
        result = json.loads(self.cli("transfer"))
        self.env["CODEX_THREAD_ID"] = "dest"
        path = self.transcript.with_name("rollout-new-dest.jsonl")
        meta = dict(type="session_meta", payload=dict(id="dest", cwd=str(self.cwd)))
        path.write_text(json.dumps(meta)+"\n"+record(result["prompt"]))
        self.run_event(session_id="dest", transcript_path=str(path), hook_event_name="UserPromptSubmit")
        with self.transcript.open("a") as stream:
            stream.write(record("请在新聊天继续", "assistant"))
        accepted = json.loads(self.cli("accept", result["code"]))
        self.assertEqual(accepted["state"], "accepted")
        self.assertIn("用户需求", accepted["handoff"])
        self.assertEqual(accepted["pending_after_snapshot"], 1)
        self.assertEqual(json.loads(self.cli("transfer", "--status"))["state"], "active")
        self.assertIn("用户需求", self.cli("search", "需求"))
        self.env["CODEX_THREAD_ID"] = "demo"
        self.assertEqual(json.loads(self.cli("transfer", "--status"))["state"], "handed_off")
        self.cli("transfer", success=False)

    @unittest.skipIf(os.name == "nt", "POSIX executable fixture")
    def test_transfer_review_to_ready(self):
        self.enable()
        fake = self.root/"codex"
        fake.write_text("""#!/usr/bin/env python3
import sys, pathlib, json
op = dict(action="ADD", key="goal", source="1", kind="goal",
          quote="用户需求", value="用户需求")
out = pathlib.Path(sys.argv[sys.argv.index("-o")+1])
out.write_text(json.dumps(dict(operations=[op])))
""")
        fake.chmod(0o700)
        self.env["PATH"] = os.pathsep.join([str(self.root), self.env["PATH"]])
        first = json.loads(self.cli("transfer"))
        self.assertEqual(first["action"], "review")
        self.assertEqual(first["synced"], 1)
        self.assertNotIn("code", first)
        status = json.loads(self.cli("transfer", "--start-review"))
        deadline = time.monotonic() + 8
        while status["action"] == "wait" and time.monotonic() < deadline:
            time.sleep(.05)
            status = json.loads(self.cli("transfer"))
        self.assertEqual(status["action"], "inspect")
        self.assertEqual(json.loads(self.cli("list")), [])
        with self.transcript.open("a") as stream:
            stream.write(record("准备交接", "assistant"))
        self.cli("draft", "apply", status["draft"]["ticket"])
        ready = json.loads(self.cli("transfer"))
        self.assertEqual(ready["state"], "ready")
        self.assertEqual(ready["pending_assistant"], 1)
        self.assertEqual(ready["cutoff"], first["cutoff"])
        self.assertEqual(json.loads(self.cli("transfer"))["code"], ready["code"])

    def test_sync_without_hooks(self):
        self.assertEqual(self.cli("sync").strip(), "1")
        self.assertEqual(self.cli("sync").strip(), "0")
        self.assertFalse(self.hooks.exists())
        self.assertIn("用户需求", self.cli("search", "需求"))
