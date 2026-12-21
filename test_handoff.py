import json
from pathlib import Path
import tempfile
import unittest

from codex_relay import handoff as h
from relay import connect, ingest, search
from test_relay import record


def change(source, quote, value, key="store", kind="decision", action="ADD"):
    return dict(action=action, key=key, source=source, kind=kind, quote=quote, value=value)


class TestHandoff(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"test.jsonl"
        self.path.write_text('{"type":"session_meta","payload":{"id":"demo"}}\n')
        self.add("采用本地缓存")

    def add(self, text, role="user"):
        with self.path.open("a", encoding="utf8") as f:
            f.write(record(text, role))
        ingest(self.db, self.path)

    def submit(self, *ops):
        plan = h.propose(self.db, lambda data: list(ops))
        h.apply(self.db, plan)
        return plan

    def test_current_only(self):
        initial = self.submit(change("1", "采用本地缓存", "采用本地缓存"))
        self.add("如果改为直查呢？")
        with self.assertRaises(ValueError):
            h.render(self.db)
        self.submit()
        self.assertIn("本地缓存", h.render(self.db))
        self.add("以后统一直查")
        self.submit(change("3", "统一直查", "统一直查", action="UPDATE"))
        self.assertNotIn("本地缓存", h.render(self.db))
        self.assertTrue(list(search(self.db, "本地缓存")))
        with self.assertRaises(ValueError):
            h.apply(self.db, initial)
        self.add("撤回要求")
        self.submit(change("4", "撤回要求", "", action="DELETE"))
        self.assertEqual(h.current(self.db), [])

    def test_existing_add_and_missing_delete_remain_blocked(self):
        self.submit(change("1", "本地缓存", "本地缓存"))
        self.add("撤回要求")
        with self.assertRaisesRegex(ValueError, "ADD store: key already exists"):
            self.submit(change("2", "撤回要求", "撤回要求"))
        with self.assertRaisesRegex(ValueError, "DELETE store.other: key missing"):
            self.submit(change("2", "撤回要求", "", key="store.other", action="DELETE"))
        self.assertEqual(h.current(self.db)[0]["value"], "本地缓存")
        self.assertEqual(h.batch(self.db)[1]["after"], 1)

    def test_selection_is_not_user_evidence(self):
        notes = [{"text":"使用本地模型", "annotation":"价格呢？"},
                 {"text":"独立提取", "annotation":"我同意"}]
        self.add("# Response annotations:\n<response-annotations>\n" + json.dumps(notes)
                 + "\n</response-annotations>\n## My request:\n继续")
        with self.assertRaises(ValueError):
            self.submit(change("2.1", "使用本地模型", "使用本地模型"))
        self.submit(change("2.2", "我同意", "独立提取"))
        proof = h.evidence(self.db, "store")
        self.assertEqual(proof["line"], 3)
        self.assertEqual(proof["message"]["selection"], "独立提取")
        self.assertNotIn("本地模型", json.dumps(proof, ensure_ascii=False))

    def test_search_distinguishes_user_comment_from_selection(self):
        notes = [{"text":"走远端", "annotation":"不可行"},
                 {"text":"独立提取", "annotation":"我同意"}]
        self.add("# Response annotations:\n<response-annotations>\n" + json.dumps(notes)
                 + "\n</response-annotations>\n## My request:\n继续")
        hit, = search(self.db, "独立提取", "user")
        self.assertEqual(hit["excerpt"], "我同意")
        self.assertEqual(hit["selection_excerpt"], "独立提取")
        self.assertEqual(hit["source"], "2.2")
        self.assertEqual(hit["matched_in"], "selection")
        self.assertFalse(list(search(self.db, "独立提取 不可行")))
        self.assertEqual(next(search(self.db, "继续"))["source"], "2")
        self.assertEqual(next(search(self.db, "独立 我同意"))["matched_in"], "both")

    def test_search_question_and_invalid_wrapper(self):
        self.add('<send_user_message_question_reply>\n[{"question":"全部启用？","answer":"仅当前"}]'
                 '\n</send_user_message_question_reply>')
        hit, = search(self.db, "全部启用", "user")
        self.assertEqual(hit["excerpt"], "仅当前")
        self.assertEqual(hit["matched_in"], "selection")
        self.assertEqual(next(search(self.db, "仅当前"))["matched_in"], "text")
        self.add("# Response annotations:\n<response-annotations>损坏")
        hit, = search(self.db, "损坏")
        self.assertEqual(hit["matched_in"], "unparsed")
        self.assertEqual(hit["excerpt"], "")

    def test_role_and_atomicity(self):
        self.add("我建议走远端", "assistant")
        first = change("1", "本地缓存", "本地缓存")
        plan = h.propose(self.db, lambda data: [first])
        plan["operations"].append(change("2", "远端", "走远端", key="bad"))
        with self.assertRaises(ValueError):
            h.apply(self.db, plan)
        self.assertEqual(h.current(self.db), [])
        self.submit(first)
        self.add("撤回", "assistant")
        with self.assertRaises(ValueError):
            self.submit(change("3", "撤回", "", kind="open", action="DELETE"))

    def test_two_projects_and_replay(self):
        other = connect(":memory:")
        self.addCleanup(other.close)
        ingest(other, self.path)
        plan = h.propose(self.db, lambda data: [])
        with self.assertRaises(ValueError):
            h.apply(other, plan)
        h.apply(self.db, plan)
        self.assertIsNone(h.propose(self.db))
        with self.assertRaises(ValueError):
            h.apply(self.db, plan)

    def test_details_and_focus(self):
        self.add("因为内存足够", "assistant")
        self.add("界面保持原样")
        self.submit(change("1", "本地缓存", "本地缓存"),
                    change("2", "内存足够", "内存足够", "why", "detail"),
                    change("3", "界面", "界面保持原样", "ui", "constraint"))
        self.assertNotIn("内存足够", h.render(self.db))
        focus = h.render(self.db, ["store", "why"])
        self.assertIn("内存足够", focus)
        self.assertNotIn("界面", focus)
        with self.assertRaises(ValueError):
            h.render(self.db, budget=5)
        with self.assertRaises(ValueError):
            h.render(self.db, ["missing"])

    def test_batch_and_retry(self):
        self.add("长消息" * 11000)
        self.assertEqual(h.batch(self.db)[1]["through"], 1)
        with self.assertRaises(RuntimeError):
            h.propose(self.db, lambda data: (_ for _ in ()).throw(RuntimeError()))
        self.submit(change("1", "采用", "采用本地缓存"))
        with self.assertRaises(ValueError):
            h.render(self.db)
        self.submit()
        self.assertIn("缓存", h.render(self.db))

    def test_append_during_review(self):
        plan = h.propose(self.db, lambda data: [change("1", "本地缓存", "采用本地缓存")])
        self.add("改为远端")
        h.apply(self.db, plan)
        with self.assertRaisesRegex(ValueError, "1 pending"):
            h.render(self.db)
        self.submit(change("2", "改为远端", "改为远端", action="UPDATE"))
        self.assertNotIn("本地缓存", h.render(self.db))

    def test_uncited_comment_visible(self):
        self.add("你这里的设计放弃了吗？")
        plan = h.propose(self.db, lambda data: [change("1", "本地缓存", "采用本地缓存")])
        self.assertEqual(h.check(self.db, plan), ["2"])

    def test_five_followup_sessions(self):
        self.submit(change("1", "采用本地缓存", "采用本地缓存"))
        for n in range(1, 6):
            path = self.path.with_name(f"session{n}.jsonl")
            path.write_text(json.dumps(dict(type="session_meta", payload=dict(id=str(n))))
                            + "\n" + record(f"进展{n}", "assistant"), encoding="utf8")
            ingest(self.db, path)
            self.submit(change(str(n+1), f"进展{n}", f"进展{n}", "latest", "progress",
                               "ADD" if n == 1 else "UPDATE"))
            text = h.render(self.db)
            self.assertIn("采用本地缓存", text)
            self.assertNotIn(f"进展{n-1}", text)
            self.assertEqual(h.evidence(self.db, "store")["session"], "demo")
            self.assertNotIn("本地缓存", h.render(self.db, ["latest"]))

    def test_no_clobber(self):
        before = self.path.read_bytes()
        with self.assertRaises(FileExistsError):
            h.write_new(self.path, "bad")
        self.assertEqual(before, self.path.read_bytes())
