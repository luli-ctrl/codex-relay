import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from codex_relay import autoembed, desktop, project, semantic, embedding_client as sf, storage
from codex_relay.cli import connect, coverage, ingest
from test_relay import record
from test_semantic import fake


class AutoEmbed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        env = patch.dict(os.environ, CODEX_THREAD_ID="demo", CODEX_HOME=str(self.root))
        env.start()
        self.addCleanup(env.stop)
        project.configure(self.root, "init")
        self.path = self.root / "sessions/2026/01/01/rollout-test-demo.jsonl"
        self.path.parent.mkdir(parents=True)
        meta = dict(type="session_meta", payload=dict(id="demo", cwd=str(self.root)))
        self.path.write_text(json.dumps(meta)+"\n"+record("历史留本地"))
        self.db = connect(storage.database_path(self.root, "demo", True))
        self.addCleanup(self.db.close)
        ingest(self.db, self.path)
        for attr, target, fn in (("spawn", project, "spawn_worker"), ("encode", sf, "encode")):
            mock = patch.object(target, fn)
            setattr(self, attr, mock.start())
            self.addCleanup(mock.stop)
        self.encode.side_effect = fake

    def enable(self, role="user"):
        autoembed.enable(self.db, self.root, "demo", role, sf.DEFAULT_MODEL, coverage)

    def add(self, *texts, role="user"):
        with self.path.open("a") as stream:
            stream.writelines(record(t, role) for t in texts)
        ingest(self.db, self.path)

    def start(self):
        self.spawn.reset_mock()
        autoembed.launch(self.db, self.root, "demo", "demo")
        self.spawn.assert_called_once()
        return self.spawn.call_args.args[-1]

    def run_job(self, ticket=None):
        autoembed.run(self.db, self.root, "demo", ticket or self.start())

    def status(self):
        return autoembed.status(self.db, self.root, "demo")

    def test_background_destination_is_pinned(self):
        data = dict(api_url="https://example.org/embeddings", model="local", dimensions=3, batch_size=1)
        path = self.root/".codex-relay/embedding.json"
        project.save(path, data)
        autoembed.enable(self.db, self.root, "demo", "user", "local", coverage)
        self.encode.side_effect = lambda texts, model: [[0,0,1] for _ in texts]
        self.add("第一条", "第二条")
        self.run_job()
        self.assertEqual(self.encode.call_args.args[0], ["第一条"])
        self.assertEqual(self.status()["pending_messages"], 1)
        ticket = self.start()
        project.save(path, dict(data, api_url="https://example.org/other"))
        self.assertEqual(self.status()["state"], "changed")
        self.run_job(ticket)
        self.encode.assert_called_once()
        self.assertEqual(self.status()["pending_messages"], 1)

    def test_default_off_and_missing_history_rejected(self):
        autoembed.launch(self.db, self.root, "demo", "demo")
        self.spawn.assert_not_called()
        with self.path.open("a") as stream:
            stream.write(record("未入库"))
        with self.assertRaisesRegex(ValueError, "sync"):
            self.enable()
        self.assertFalse(self.status()["enabled"])
        self.encode.assert_not_called()

    def test_dedup_filters_and_history_across_sessions(self):
        self.enable()
        self.add("历史留本地", "保留", "保留", "联系 demo@example.org", "pk-"+"x"*40,
                 "参考 https://example.org", "文件 /home/demo/private.txt")
        self.add("来自助手", role="assistant")
        with self.db:
            self.db.execute("INSERT INTO messages VALUES('another',99,'user','其他对话')")
        self.run_job()
        self.encode.assert_called_once_with(["保留"], sf.endpoint(sf.DEFAULT_MODEL))
        self.assertEqual(self.status()["skipped_messages"], 4)
        self.assertEqual(self.status()["pending_messages"], 0)
        self.add("保留")
        self.run_job()
        self.encode.assert_called_once()
        self.assertEqual(self.status()["added"], 1)

    def test_private_decoded_selection_skips_whole_message(self):
        note = [{"text": "demo@example.org", "annotation": "同意"}]
        self.enable()
        self.add("# Response annotations:\n<response-annotations>"+
                 json.dumps(note).replace("@", r"\u0040")+"</response-annotations>\n## My request:\n其他")
        self.run_job()
        self.encode.assert_not_called()
        self.assertEqual(self.status()["skipped_messages"], 1)

    def test_frozen_range_single_worker_and_off(self):
        self.enable()
        self.add("第一批")
        with self.assertRaisesRegex(ValueError, "Already enabled"):
            self.enable("all")
        ticket = self.start()
        self.add("第二批")
        autoembed.launch(self.db, self.root, "demo", "demo")
        self.spawn.assert_called_once()
        self.run_job(ticket)
        self.encode.assert_called_once_with(["第一批"], sf.endpoint(sf.DEFAULT_MODEL))
        self.assertEqual(self.status()["pending_messages"], 1)
        ticket = self.start()
        autoembed.disable(self.db)
        self.run_job(ticket)
        self.enable()
        self.add("第三批")
        self.run_job()
        self.assertEqual(self.encode.call_args.args[0], ["第三批"])

    def test_long_message_checkpoint_and_retry(self):
        self.enable("all")
        self.add("".join(chr(97+i)*720 for i in range(10)), role="assistant")
        self.run_job()
        self.assertEqual(self.status()["added"], sf.BATCH)
        self.assertEqual(self.status()["pending_messages"], 1)
        self.encode.side_effect = sf.EmbeddingError("private provider error")
        self.run_job()
        self.assertEqual(self.status()["error"], "EmbeddingError")
        self.assertNotIn("private", str(self.status()))
        self.spawn.reset_mock()
        autoembed.launch(self.db, self.root, "demo", "demo")
        self.spawn.assert_not_called()
        autoembed.retry(self.db, self.root, "demo", "demo")
        self.encode.side_effect = fake
        self.run_job()
        self.assertEqual(self.status()["pending_messages"], 0)
        self.assertEqual(self.status()["added"], 10)
        self.assertEqual(semantic.build(self.db)["remaining"], 1)

    def test_disable_and_resume_revoke_permission(self):
        self.enable()
        self.add("工作")
        ticket = self.start()
        project.configure(self.root, "disable")
        project.configure(self.root, "enable")
        self.run_job(ticket)
        self.assertFalse(self.status()["enabled"])
        self.enable()
        self.add("新工作")
        ticket = self.start()
        with patch.object(desktop, "route", side_effect=ValueError("handed off")):
            self.run_job(ticket)
            self.assertFalse(self.status()["enabled"])
        self.encode.assert_not_called()

    def test_expired_worker_cannot_replace_new_job(self):
        self.enable()
        self.add("新工作")
        with patch("time.time", return_value=1):
            old = self.start()
        self.assertEqual(self.status()["state"], "expired")
        autoembed.retry(self.db, self.root, "demo", "demo")
        new = self.start()
        self.run_job(old)
        self.encode.assert_not_called()
        self.run_job(new)
        self.encode.assert_called_once()
