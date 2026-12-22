import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from codex_relay import desktop, drafts, handoff, project, review, storage
from codex_relay.cli import connect, coverage, ingest
from test_relay import record


def op(text, source="1", key="storage", action="ADD", kind="decision"):
    return dict(source=source, key=key, action=action, kind=kind, quote=text,
                value=text if action != "DELETE" else "")


class Checks(unittest.TestCase):
    def evaluate(self, text, operation, current=(), more=(), **attrs):
        msg = dict(id="1", text=text, role="user", **attrs)
        data = dict(current=current, messages=[msg, *more])
        handoff.validate(data, [operation])
        return review.assess(data, [operation])

    def test_discussion_questions_and_ambiguous_confirmations(self):
        for text, label in (("如果存储方案改用远端呢？", "question"),
                            ("如果存储方案改用远端", "discussion"),
                            ("建议存储方案采用远端", "discussion"),
                            ("可以", "confirmation"), ("我同意", "confirmation"),
                            ("取消原来的决定", "withdrawal"), ("继续往下", "other")):
            with self.subTest(text=text):
                result = self.evaluate(text, op(text))
                self.assertFalse(result["eligible"])
                self.assertIn(label, result["changes"][0]["issues"])

    def test_do_not_reinterpret_or_follow_quotes(self):
        text = "缓存策略必须采用本地缓存"
        change = op(text, kind="constraint")
        self.assertTrue(self.evaluate(text, change)["eligible"])
        self.assertFalse(self.evaluate(text, change, selection="旧方案")["eligible"])
        self.assertFalse(self.evaluate(text, dict(change, value="允许远端缓存"))["eligible"])
        self.assertFalse(self.evaluate("不要" + text, change)["eligible"])
        self.assertFalse(self.evaluate(text, op(text))["eligible"])

    def test_negation_prior_state_and_compound_statement(self):
        for text in ("存储方案禁止采用远端", "以前存储方案采用远端", "存储方案采用远端或本地",
                     "存储方案采用远端后再测试", "存储方案采用本地改为远端", "存储方案不要采用远端"):
            self.assertFalse(self.evaluate(text, op(text))["eligible"], text)

    def test_updates_must_use_the_exact_previous_subject_and_key(self):
        current = [op("存储方案采用文件")]
        for text, action, key in (("检索方案改用向量", "UPDATE", "storage"),
                                  ("存储方案采用数据库", "ADD", "other"),
                                  ("存储方案改用数据库", "ADD", "other"),
                                  ("删除原来的决定", "DELETE", "storage")):
            self.assertFalse(self.evaluate(text, op(text, key=key, action=action), current)["eligible"])
        text = "存储方案改用数据库"
        result = self.evaluate(text, op(text, action="UPDATE"), current)
        self.assertTrue(result["eligible"])
        self.assertEqual(result["changes"][0]["before"], "存储方案采用文件")
        self.assertEqual(result["changes"][0]["after"], text)

    def test_whole_batch_requires_coverage(self):
        text = "存储方案采用文件"
        for role in ("assistant", "user"):
            msg = dict(id="2", role=role, text="还有一条重要限制")
            result = self.evaluate(text, op(text), more=[msg])
            self.assertFalse(result["eligible"])
            self.assertIn("uncited_"+role+":2", result["reasons"])
        result = review.assess(dict(current=[], messages=[]), [])
        self.assertFalse(result["eligible"])
        self.assertIn("empty_plan", result["reasons"])

    def test_competing_changes_are_not_merged(self):
        choices = ["缓存策略采用本地", "缓存策略采用远端"]
        data = dict(current=[], messages=[dict(id=str(n), role="user", text=t)
                                          for n, t in enumerate(choices)])
        ops = [op(t, str(n), "store"+str(n)) for n, t in enumerate(choices)]
        result = review.assess(data, ops)
        self.assertFalse(result["eligible"])
        self.assertTrue(all("possible_conflict" in c["issues"] for c in result["changes"]))


class Automatic(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        env = patch.dict(os.environ, CODEX_THREAD_ID="demo", CODEX_HOME=str(self.root))
        env.start()
        self.addCleanup(env.stop)
        self.path = self.root / "sessions/2026/01/01/rollout-test-demo.jsonl"
        self.path.parent.mkdir(parents=True)
        meta = dict(type="session_meta", payload=dict(id="demo", cwd=str(self.root)))
        self.path.write_text(json.dumps(meta)+"\n")
        project.configure(self.root, "init")
        self.db = connect(storage.database_path(self.root, "demo", True))
        self.addCleanup(self.db.close)
        ingest(self.db, self.path)
        drafts.policy(self.root, "on", on_change=True)

    def policy(self, mode="status"):
        return drafts.apply_policy(self.db, self.root, "demo", "demo", mode, coverage)

    def add(self, text, role="user"):
        with self.path.open("a") as f:
            f.write(record(text, role))
        ingest(self.db, self.path)

    def run_draft(self, ops, automatic=True, during=None):
        ticket = drafts.reserve(self.db, automatic, 1)
        self.assertIsNotNone(ticket)

        def runner(data):
            self.assertFalse(self.db.in_transaction)
            if during:
                during()
            return ops

        drafts.run(self.db, self.root, ticket, runner, task="demo")
        return drafts.inspect(self.db)

    def test_only_new_automatic_drafts(self):
        self.assertFalse(self.policy()["enabled"])
        self.add("存储方案采用文件")
        self.policy("on")
        info = self.run_draft([op("存储方案采用文件")])
        self.assertTrue(info["review"]["eligible"])
        self.assertEqual(info["review"]["hold"], "before_opt_in")
        self.assertEqual(info["state"], "ready")
        self.assertEqual(handoff.current(self.db), [])
        drafts.resolve(self.db, info["ticket"], True)
        self.add("存储方案改用数据库")
        info = self.run_draft([op("存储方案改用数据库", "2", action="UPDATE")], False)
        self.assertEqual(info["state"], "ready")
        self.assertEqual(handoff.current(self.db)[0]["value"], "存储方案采用文件")

    def test_add_and_correct_with_evidence(self):
        self.policy("on")
        self.add("存储方案采用文件")
        self.add("已完成初版", "assistant")
        info = self.run_draft([op("存储方案采用文件"), op("已完成初版", "2", "build", kind="progress")])
        self.assertEqual(info["reviewed"], 2)
        self.add("存储方案改用数据库")
        self.add("好的。", "assistant")
        self.run_draft([op("存储方案改用数据库", "3", action="UPDATE")])
        self.assertEqual(self.policy()["applied_batches"], 2)
        self.assertEqual(self.policy()["last_through"], 4)
        self.assertEqual(handoff.evidence(self.db, "storage")["source"], "3")
        self.assertNotIn("文件", handoff.current(self.db)[1]["value"])
        self.assertEqual(drafts.stats(self.db)["pending"], 0)

    def test_append_during_review_keeps_memory_unchanged(self):
        self.policy("on")
        self.add("存储方案采用文件")
        info = self.run_draft([op("存储方案采用文件")], during=lambda: self.add("等等，撤回"))
        self.assertEqual(info["state"], "ready")
        self.assertEqual(info["pending"], 2)
        self.assertEqual(info["review"]["hold"], "newer_messages")
        self.assertEqual(handoff.current(self.db), [])

    def test_mixed_sessions_stay_pending(self):
        self.policy("on")
        with self.db:
            self.db.execute("INSERT INTO messages VALUES('other',11,'user','存储方案采用文件')")
        info = self.run_draft([op("存储方案采用文件")])
        self.assertEqual(info["review"]["hold"], "different_chat")
        self.assertEqual(info["reviewed"], 0)

    def test_repeated_enable_cannot_move_opt_in_boundary(self):
        self.policy("on")
        self.add("存储方案采用文件")
        with self.assertRaises(ValueError):
            self.policy("on")
        self.assertEqual(self.policy()["after"], 0)

    def test_off_during_review_blocks_update(self):
        self.policy("on")
        self.add("存储方案采用文件")
        info = self.run_draft([op("存储方案采用文件")], during=lambda: self.policy("off"))
        self.assertEqual(info["state"], "ready")
        self.assertEqual(info["reviewed"], 0)

    def test_project_disable_and_handoff_invalidate_policy(self):
        self.policy("on")
        project.configure(self.root, "disable")
        project.configure(self.root, "enable")
        self.assertFalse(self.policy()["enabled"])
        self.policy("on")
        drafts.policy(self.root, "off")
        drafts.policy(self.root, "on")
        self.assertFalse(self.policy()["enabled"])
        self.policy("on")
        with patch.object(desktop, "route", side_effect=ValueError("handed off")):
            self.assertFalse(self.policy()["enabled"])

    def test_uncited_correction_and_empty_plan_require_review(self):
        self.policy("on")
        self.add("存储方案采用文件")
        self.add("存储方案改为远端")
        info = self.run_draft([op("存储方案采用文件")])
        self.assertEqual(info["review"]["inputs"][1]["intent"], "correction")
        self.assertFalse(info["review"]["eligible"])
        self.assertEqual(info["uncited_user_inputs"], ["2"])
        drafts.resolve(self.db, info["ticket"], False)
        info = self.run_draft([])
        self.assertEqual(info["reviewed"], 0)
        self.assertEqual(info["state"], "ready")

    def test_event_below_threshold_is_optional_and_ignores_selection(self):
        self.add('# Response annotations:\n<response-annotations>' +
                 json.dumps([dict(text="存储方案改用远端", annotation="怎么做？")]) +
                 '</response-annotations>\n## My request:\n')
        self.assertFalse(drafts.audit(self.db)["trigger"])
        self.assertIsNone(drafts.reserve(self.db, True, on_change=True))
        self.add("缓存策略改用本地")
        self.assertTrue(drafts.audit(self.db)["trigger"])
        self.assertIsNone(drafts.reserve(self.db, True))
        self.assertIsNotNone(drafts.reserve(self.db, True, on_change=True))

    def test_annotation_assent_and_turn_threshold(self):
        self.add('# Response annotations:\n<response-annotations>' +
                 json.dumps([dict(text="使用新方案", annotation="这个很好，做吧"),
                             dict(text="改用文件", annotation="怎么做？")]) +
                 '</response-annotations>\n## My request:\n')
        self.add("正在确认", "assistant")
        info = drafts.audit(self.db)
        self.assertEqual([m["intent"] for m in info["inputs"]], ["confirmation","question"])
        self.assertTrue(info["trigger"])
        self.assertEqual(drafts.stats(self.db)["pending_turns"],1)
        self.assertIsNone(drafts.reserve(self.db,True,every_turns=2))
        self.add("更多背景")
        self.assertIsNotNone(drafts.reserve(self.db,True,every_turns=2))
        self.assertIsNone(drafts.reserve(self.db,True,compact=True))
        self.assertEqual(review.intent("这个很好，做吧？"),"question")
        self.assertNotEqual(review.intent("先不要做吧"),"confirmation")

    def test_precompact_must_be_enabled_and_never_duplicates(self):
        event = dict(hook_event_name="PreCompact", session_id="demo",
                     cwd=str(self.root), transcript_path=str(self.path))
        with self.path.open("a") as stream:
            stream.write(record("描述一个背景"))
        with patch.object(project, "spawn_worker") as spawn:
            project.capture(self.root, event, connect, ingest)
            self.assertEqual(drafts.stats(self.db)["pending_turns"], 1)
            spawn.assert_not_called()
            drafts.policy(self.root, "on", before_compact=True)
            for _ in range(2):
                project.capture(self.root, event, connect, ingest)
            spawn.assert_called_once()
            self.assertTrue(drafts.stats(self.db)["automatic"])

    def test_locked_auto_update_is_held(self):
        self.policy("on")
        self.add("存储方案采用文件")
        self.run_draft([op("存储方案采用文件")])
        with self.db:
            self.db.execute("INSERT INTO memory_locks VALUES('storage')")
        self.add("存储方案改用数据库")
        status=self.run_draft([op("存储方案改用数据库","2",action="UPDATE")])
        self.assertEqual(status["review"]["hold"],"locked")
        self.assertEqual(status["locked"],["storage"])
        self.assertEqual(handoff.current(self.db)[0]["value"],"存储方案采用文件")

    def test_settings_confirmation_owner_and_scope(self):
        from codex_relay import ui
        def call(action, **kw):
            return ui.dispatch(self.root,None,dict(action=action, task="demo", **kw))

        def update(feature, enabled, **kwargs):
            status=call("settings")
            data=dict(feature=feature,enabled=enabled,confirm=True,owner=status["owner"],
                      revision=status["revision"])
            data.update(kwargs)
            return call("configure", **data)

        update("extract",False)
        self.assertFalse(call("settings")["extract"]["enabled"])
        rules=dict(min_chars=20000,every_turns=4,on_change=True,before_compact=True)
        for invalid in (dict(confirm=False),dict(owner="unknown"),dict(revision="old"),
                        dict(every_turns=-1),dict(before_compact="yes")):
            with self.assertRaises(ValueError):
                update("extract",True,**{**rules,**invalid})
        update("extract",True,**rules)
        self.assertEqual(call("settings")["extract"],dict(enabled=True,**rules))
        update("apply",True)
        self.assertTrue(call("settings")["apply"]["enabled"])
        with self.assertRaises(ValueError):
            update("embed",True,role="user",model=ui.embedding_client.DEFAULT_MODEL)
        update("embed",True,role="user",model=ui.embedding_client.DEFAULT_MODEL,send=True)
        self.assertEqual(call("settings")["embed"]["role"],"user")
        update("extract",False)
        self.assertFalse(call("settings")["apply"]["enabled"])
        self.assertTrue(call("settings")["embed"]["enabled"])
        update("embed",False)
        self.assertFalse(call("settings")["embed"]["enabled"])
        with self.path.open("a") as f:
            f.write(record("尚未同步的消息"))
        with self.assertRaises(ValueError):
            update("embed",True,role="user",model=ui.embedding_client.DEFAULT_MODEL,send=True)
