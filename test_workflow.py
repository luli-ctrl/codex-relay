import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from codex_relay import desktop, drafts, project, handoff, storage
from codex_relay.cli import connect, ingest
from test_relay import record


def demo(data):
    return [dict(action="ADD", key="storage", value="禁止缓存", kind="constraint",
                 source="1", quote="不要缓存")]


class Workflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.file = self.root / "example.jsonl"
        meta = dict(type="session_meta", payload=dict(id="demo", cwd=str(self.root)))
        self.file.write_text(json.dumps(meta)+"\n"+record("不要缓存")+record("尚未核验"))
        self.path = storage.database_path(self.root, "demo", True)
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        ingest(self.db, self.file)

    def ready(self):
        ticket = drafts.reserve(self.db)
        drafts.run(self.db, self.root, ticket, demo)
        return ticket

    def test_single_proposal_and_new_input(self):
        ticket = self.ready()
        self.assertEqual(drafts.inspect(self.db)["uncited_user_inputs"], ["2"])
        with self.file.open("a") as f:
            f.write(record("需要更正"))
        ingest(self.db, self.file)
        self.assertIsNone(drafts.reserve(self.db))
        self.assertFalse(handoff.current(self.db))
        with self.assertRaises(ValueError):
            drafts.resolve(self.db, "wrong", True)
        drafts.resolve(self.db, ticket, True)
        self.assertEqual(drafts.stats(self.db)["pending"], 1)
        with self.assertRaises(ValueError):
            desktop.snapshot(self.db, self.path.parent)

    def test_expired_and_replaced(self):
        with patch("time.time", return_value=1):
            old = drafts.reserve(self.db)
            self.assertIsNone(drafts.reserve(self.db))
        self.assertEqual(drafts.stats(self.db)["state"], "expired")
        new = drafts.reserve(self.db)
        drafts.finish(self.db, old, "failed")
        self.assertEqual(drafts.stats(self.db)["ticket"], new)
        self.assertEqual(drafts.stats(self.db)["state"], "running")

    def test_failure_and_privacy(self):
        def broken(data):
            raise RuntimeError("private input")
        ticket = drafts.reserve(self.db)
        drafts.run(self.db, self.root, ticket, broken)
        info = drafts.inspect(self.db)
        self.assertEqual(info["state"], "failed")
        self.assertNotIn("private", str(info))
        self.assertIsNone(drafts.reserve(self.db, True, 1))
        self.assertIsNotNone(drafts.reserve(self.db))

    def test_invalid_is_reviewable_but_blocked(self):
        ticket = drafts.reserve(self.db)
        drafts.run(self.db, self.root, ticket, lambda data: [dict(demo(data)[0], quote="缺失")])
        self.assertEqual(drafts.inspect(self.db)["state"], "invalid")
        with self.assertRaises(ValueError):
            drafts.resolve(self.db, ticket, True)
        drafts.resolve(self.db, ticket, False)
        self.assertEqual(drafts.stats(self.db)["reviewed"], 0)

    def test_missing_update_explained_without_changing_or_applying_draft(self):
        key = "progress.release-candidate"
        op = dict(demo(None)[0], key=key, action="UPDATE", kind="progress")
        ticket = drafts.reserve(self.db)
        drafts.run(self.db, self.root, ticket, lambda data: [demo(data)[0], op])
        self.assertNotIn(key, str(drafts.stats(self.db)))
        info = drafts.inspect(self.db)
        self.assertEqual(info["state"], "invalid")
        self.assertIn("UPDATE " + key, info["validation_error"])
        self.assertIn("ADD", info["validation_error"])
        plan = info["proposal"]
        self.assertEqual(plan["operations"][1], op)
        with self.assertRaises(ValueError):
            drafts.resolve(self.db, ticket, True)
        with self.assertRaisesRegex(ValueError, "key missing"):
            handoff.apply(self.db, plan)
        self.assertEqual(handoff.current(self.db), [])
        self.assertEqual(drafts.stats(self.db)["reviewed"], 0)
        drafts.resolve(self.db, ticket, False)
        plan["operations"][1]["action"] = "ADD"
        handoff.apply(self.db, plan)
        self.assertEqual({m["key"] for m in handoff.current(self.db)}, {"storage", key})

    def test_opt_in_threshold_disable(self):
        project.configure(self.root, "init")
        with patch("subprocess.Popen") as popen:
            drafts.launch(self.db, self.root, "demo", True)
            drafts.policy(self.root, "on", 100)
            drafts.launch(self.db, self.root, "demo", True)
            popen.assert_not_called()
            drafts.policy(self.root, "on", 1)
            drafts.launch(self.db, self.root, "demo", True)
            drafts.launch(self.db, self.root, "demo", True)
            popen.assert_called_once()
        project.configure(self.root, "disable")
        ticket = drafts.stats(self.db)["ticket"]
        drafts.run(self.db, self.root, ticket, demo)
        self.assertEqual(drafts.stats(self.db)["state"], "cancelled")

    def test_preview_is_read_only_without_a_chat(self):
        drafts.resolve(self.db, self.ready(), True)
        full = desktop.snapshot(self.db, self.path.parent)
        before = self.path.read_bytes()
        with patch.dict(os.environ, {}, clear=True):
            report = desktop.preview(self.root, full)
        self.assertEqual(report["task"], "demo")
        self.assertEqual(report["reviewed"], 2)
        self.assertEqual(report["pending_after_snapshot"], 0)
        self.assertEqual(report["handoff"]+"\n", full.read_text())
        self.assertEqual(before, self.path.read_bytes())
        self.assertFalse(desktop.registry(self.root).exists())

    def test_preview_flags_new_user_input_without_echoing_it(self):
        drafts.resolve(self.db, self.ready(), True)
        full = desktop.snapshot(self.db, self.path.parent)
        with self.file.open("a") as f:
            f.write(record("新的限制")+record("收到", "assistant"))
        ingest(self.db, self.file)
        report = desktop.preview(self.root, full)
        self.assertEqual(report["pending_after_snapshot"], 2)
        self.assertEqual(report["pending_user_messages"], 1)
        self.assertNotIn("新的限制", str(report))
        self.assertEqual(desktop.route(self.root, "demo"), "demo")
        self.assertEqual(desktop.route(self.root, "next"), "next")
        op = dict(demo(None)[0], action="UPDATE", source="3", value="新的限制", quote="新的限制")
        handoff.apply(self.db, handoff.propose(self.db, lambda _: [op]))
        with self.assertRaisesRegex(ValueError, "current full"):
            desktop.preview(self.root, full)

    def test_preview_rejects_topic_modified_and_foreign_snapshots(self):
        drafts.resolve(self.db, self.ready(), True)
        full = desktop.snapshot(self.db, self.path.parent)
        topic = desktop.snapshot(self.db, self.path.parent, ["storage"])
        other = self.root/"other"
        other.mkdir()
        with self.assertRaises(ValueError):
            desktop.preview(other, full)
        self.assertFalse((other/".codex-relay").exists())
        with self.assertRaises(ValueError):
            desktop.preview(self.root, topic)
        full.write_text("edited")
        with self.assertRaises(ValueError):
            desktop.preview(self.root, full)
        self.assertFalse(desktop.registry(self.root).exists())

    def test_task_resume_and_subsequent_hook(self):
        drafts.resolve(self.db, self.ready(), True)
        folder = self.path.parent
        topic = desktop.snapshot(self.db, folder, ["storage"])
        full = desktop.snapshot(self.db, folder)
        self.assertEqual(full, desktop.snapshot(self.db, folder))
        with patch.dict(os.environ, CODEX_THREAD_ID="next"):
            with self.assertRaises(ValueError):
                desktop.resume(self.root, topic, connect)
            self.assertEqual(desktop.route(self.root,"next"), "next")
            desktop.resume(self.root, full, connect)
            self.assertEqual(desktop.route(self.root, "next"), "demo")
            with self.assertRaises(ValueError):
                desktop.route(self.root, "demo")
            project.configure(self.root, "init")
            meta = dict(type="session_meta", payload=dict(id="next", cwd=str(self.root)))
            self.file.write_text(json.dumps(meta)+"\n"+record("下一个窗口"))
            project.capture(self.root, dict(hook_event_name="Stop", session_id="next",
                            cwd=str(self.root), transcript_path=str(self.file)), connect, ingest)
            self.assertEqual(drafts.stats(self.db)["pending"], 1)
            self.assertEqual(desktop.resume(self.root, full, connect)["pending_after_snapshot"], 1)
        with patch.dict(os.environ, CODEX_THREAD_ID="third"):
            full.write_text("tampered")
            with self.assertRaises(ValueError):
                desktop.resume(self.root, full, connect)
            self.assertEqual(desktop.route(self.root, "next"), "demo")

    def test_no_rebinding_unrelated_conversation(self):
        drafts.resolve(self.db, self.ready(), True)
        full = desktop.snapshot(self.db, self.path.parent)
        second = connect(storage.database_path(self.root, "other", True))
        self.addCleanup(second.close)
        ingest(second, self.file)
        with patch.dict(os.environ, CODEX_THREAD_ID="other"):
            with self.assertRaisesRegex(ValueError, "fresh chat"):
                desktop.resume(self.root, full, connect)
        self.assertEqual(desktop.route(self.root, "demo"), "demo")

    def test_skill_installs_only_locally(self):
        skill = desktop.install_skill(self.root)
        self.assertTrue((skill/"agents/openai.yaml").is_file())
        self.assertEqual(skill, desktop.install_skill(self.root))
        (skill/"SKILL.md").write_text("my notes")
        with self.assertRaises(ValueError):
            desktop.install_skill(self.root)
        self.assertEqual((skill/"SKILL.md").read_text(), "my notes")

    def test_question_is_not_user_evidence(self):
        raw = '<send_user_message_question_reply>\n[{"question":"同步所有工程？","answer":"仅当前"}]\n</send_user_message_question_reply>'
        answer, = handoff.split_message(42, "user", raw)
        self.assertEqual(answer["text"], "仅当前")
        self.assertEqual(answer["selection"], "同步所有工程？")
