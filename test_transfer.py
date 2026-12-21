"""Exercise the desktop protocol with isolated files and simulated Codex chats."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from codex_relay import desktop, drafts, handoff, project, storage, transfer
from codex_relay.cli import _scan, connect, ingest
from test_relay import record


class Transfer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root / "demo workspace"
        self.project.mkdir()
        env = patch.dict(os.environ, CODEX_HOME=str(self.root), CODEX_THREAD_ID="first")
        env.start()
        self.addCleanup(env.stop)
        project.configure(self.project, "init")
        self.source = self.chat("first", "采用本地缓存")
        self.database = storage.database_path(self.project, "first", True)
        self.db = connect(self.database)
        self.addCleanup(self.db.close)
        ingest(self.db, self.source)
        self.review()
        self.dest = self.chat("next", "请接管任务")

    def chat(self, session, text, cwd=None):
        path = self.root / "sessions/2026/01/01" / f"rollout-test-{session}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        meta = dict(type="session_meta", payload=dict(id=session, cwd=str(cwd or self.project)))
        path.write_text(json.dumps(meta)+"\n"+record(text))
        return path

    def review(self, update=False):
        def runner(data):
            msg = data["messages"][-1]
            return [dict(action="UPDATE" if update else "ADD", key="cache", kind="decision",
                         source=msg["id"], value=msg["text"], quote=msg["text"])]
        handoff.apply(self.db, handoff.propose(self.db, runner))

    def prepare(self, session="first", start=False):
        ingest(self.db, project.session_file(session), session, root=self.project, require_complete=True)
        result = transfer.prepare(self.db, self.project, "first", session, start_review=start)
        if result["state"] == "ready" and session == "first":
            self.chat("next", result["prompt"])
        return result

    def accept(self, code, session="next", root=None):
        with patch.dict(os.environ, CODEX_THREAD_ID=session):
            return transfer.accept(root or self.project, code, connect, _scan, ingest)

    def test_desktop_opener_requires_exact_owner_prompt_and_first_action(self):
        info = self.prepare()
        meta = self.dest.read_text().splitlines()[0] + "\n"
        output = ("<codex_delegation>\n  <source_thread_id>first</source_thread_id>\n"
                  f"  <input>{info['prompt']}</input>\n</codex_delegation>")
        item = dict(type="function_call_output", namespace="codex_app", name="create_thread", output=output)
        def write(payload, prior="", tail=""):
            self.dest.write_text(meta + json.dumps(dict(type="event_msg",payload=dict(type="task_started")))
                                 + "\n" + record("<environment_context>...") + prior
                                 + json.dumps(dict(type="response_item",payload=payload)) + "\n" + tail)
        for bad in (dict(item,namespace="other"), dict(item,name="shell"), dict(item,call_id="tool"),
                    dict(item,output=output.replace("first","other")), dict(item,output=output+"extra")):
            write(bad)
            with self.assertRaisesRegex(ValueError, "fresh"):
                self.accept(info["code"])
        write(item, prior=record("earlier conversation", "assistant"))
        with self.assertRaisesRegex(ValueError, "fresh"):
            self.accept(info["code"])
        write(item, tail=record("another user request"))
        with self.assertRaisesRegex(ValueError, "fresh"):
            self.accept(info["code"])
        def retry(text):
            payload = dict(item, name="send_message_to_thread", output=text)
            return (record("checking status", "assistant")
                    + json.dumps(dict(type="event_msg", payload=dict(type="task_started"))) + "\n"
                    + json.dumps(dict(type="response_item", payload=payload)) + "\n")
        write(item, tail=retry(output + "changed"))
        with self.assertRaisesRegex(ValueError, "fresh"):
            self.accept(info["code"])
        write(item, tail=retry(output))
        self.assertEqual(self.accept(info["code"])["state"], "accepted")

    def test_one_time_takeover_and_future_capture(self):
        info = self.prepare()
        self.assertEqual(info["state"], "ready")
        self.assertEqual(self.prepare()["code"], info["code"])
        self.assertEqual(transfer.status(self.project)["state"], "issued")
        self.assertNotIn(info["code"], str(transfer.status(self.project)))
        self.assertIn("relay accept "+info["code"], info["prompt"])
        self.assertNotIn(str(self.project), info["prompt"])
        self.assertNotIn("采用本地缓存", info["prompt"])
        self.assertEqual(desktop.route(self.project, "next"), "next")
        result = self.accept(info["code"])
        self.assertIn("采用本地缓存", result["handoff"])
        self.assertEqual(desktop.route(self.project, "next"), "first")
        with self.assertRaises(ValueError):
            desktop.route(self.project, "first")
        self.chat("other", "不应收到任务")
        with self.assertRaisesRegex(ValueError, "consumed"):
            self.accept(info["code"], "other")
        self.assertEqual(desktop.route(self.project, "next"), "first")
        project.capture(self.project, dict(hook_event_name="Stop", session_id="next",
                        cwd=str(self.project), transcript_path=str(self.dest)), connect, ingest)
        self.assertEqual(drafts.stats(self.db)["pending"], 1)
        self.assertFalse(storage.database_path(self.project, "next").exists())

    def test_retired_hook_is_local_only_and_searchable(self):
        from codex_relay import cli, diagnostics, semantic, ui
        self.accept(self.prepare()["code"])
        drafts.policy(self.project, "on", 1, True)
        before = drafts.stats(self.db)
        cached = semantic.build(self.db, send=False)
        note = '# Response annotations:\n<response-annotations>[{"text":"原方案","annotation":"更正证据"}]</response-annotations>'
        with self.source.open("a") as f:
            f.write(record("本地补充记录")+record(note)+record("答复记录","assistant"))
        self.assertEqual(cli.coverage(self.project)["mode"], "followup")
        with patch("codex_relay.autoembed.launch") as embed, patch("codex_relay.drafts.launch") as draft:
            for event in project.EVENTS:
                project.capture(self.project, dict(hook_event_name=event, session_id="first",
                                cwd=str(self.project), transcript_path=str(self.source)), connect, ingest)
            embed.assert_not_called()
            draft.assert_not_called()
        self.assertEqual(cli.coverage(self.project)["missing"], 0)
        self.assertEqual(semantic.build(self.db, send=False), cached)
        self.assertEqual(drafts.stats(self.db), before)
        self.assertIsNone(handoff.batch(self.db))
        self.assertEqual(handoff.current(self.db)[0]["value"], "采用本地缓存")
        self.assertTrue(diagnostics.doctor(self.db,self.project,None)["ok"])
        self.assertEqual(len(list(cli.search(self.db,"记录"))),2)
        hits = list(cli.search(self.db,"更正证据",role="user"))
        self.assertEqual(len(hits),1)
        self.assertTrue(hits[0]["followup"])
        self.assertEqual(hits[0]["selection_excerpt"], "原方案")
        self.assertEqual(len(list(cli.search(self.db,"本地"))),2)
        self.assertEqual(ui.overview(self.db,self.project,"first")["followups"],3)
        self.assertEqual(len(ui.history(self.db,dict(followup=True,role="user"))["messages"]),2)
        self.assertFalse(ui.history(self.db,dict(pending=True))["messages"])
        self.assertEqual(len(ui.history(self.db,dict(query="记录"))["messages"]),2)

    def test_gap_check_repair_and_pagination(self):
        from codex_relay import cli, ui
        self.accept(self.prepare()["code"])
        self.chat("other","无关聊天")
        with self.source.open("a") as f:
            for i in range(24):
                f.write(record("补充内容 "+str(i)))
        initial = self.database.read_bytes()
        result = cli.gaps(self.project,"first")
        self.assertFalse(result["ok"])
        self.assertEqual(self.database.read_bytes(),initial)
        self.assertEqual(len(result["chats"]),2)
        self.assertEqual(result["chats"][1]["missing_user_messages"],24)
        self.assertNotIn("补充内容",str(result))
        outcome = ui.dispatch(self.project,None,dict(action="repair",task="first"))
        self.assertEqual(outcome["chats"][1]["added"],24)
        self.assertEqual(outcome["chats"][0]["added"],1)
        self.assertTrue(cli.gaps(self.project,"first")["ok"])
        with self.dest.open("a") as f:
            f.write(record("接管后继续"))
        with self.source.open("a") as f:
            f.write(record("新补充"))
        cli.gaps(self.project,"first",repair=True)
        self.assertFalse(any(c["added"] for c in cli.gaps(self.project,"first",repair=True)["chats"]))
        self.assertEqual(drafts.stats(self.db)["pending"],2)
        with patch.object(ui,"PAGE",1):
            rows, cursor = [], None
            for _ in range(32):
                page = ui.history(self.db,dict(before=cursor))
                rows.extend(page["messages"])
                cursor = page["before"]
                if cursor is None:
                    break
        self.assertEqual([r["row"] for r in rows],[-25,3,*range(-24,0),2,1])
        self.assertFalse(any(r["pending"] for r in rows if r["followup"]))
        self.assertFalse(list(cli.search(self.db,"无关聊天")))

    def test_followups_require_active_chat_and_explicit_selection(self):
        from codex_relay import cli, ui
        self.accept(self.prepare()["code"])
        with self.source.open("a") as f:
            f.write(record("旧窗口补充甲")+record("旧窗口补充乙"))
        cli.gaps(self.project,"first",repair=True)
        number = next(cli.search(self.db,"补充甲"))["followup_id"]
        with self.assertRaises(ValueError):
            cli.include_followups(self.db,self.project,"first",[number])
        with patch.dict(os.environ, CODEX_THREAD_ID="next"):
            with self.assertRaises(ValueError):
                cli.include_followups(self.db,self.project,"first",[number,9999])
            self.assertEqual(ui.overview(self.db,self.project,"first")["followups"],2)
            result = cli.include_followups(self.db,self.project,"first",[number])
            self.assertEqual(result["queued"],1)
            with self.assertRaises(ValueError):
                cli.include_followups(self.db,self.project,"first",[number])
        self.assertEqual(ui.overview(self.db,self.project,"first")["followups"],1)
        self.assertEqual(len(list(cli.search(self.db,"旧窗口补充"))),2)
        self.assertNotIn("followup",next(cli.search(self.db,"补充甲")))
        self.assertIn("旧窗口补充甲", str(handoff.batch(self.db)[1]["messages"]))
        self.assertNotIn("旧窗口补充乙", str(handoff.batch(self.db)[1]["messages"]))
        self.assertEqual(handoff.current(self.db)[0]["value"], "采用本地缓存")

    def test_gap_repair_skips_changed_prefix_and_incomplete_line(self):
        from codex_relay import cli
        self.accept(self.prepare()["code"])
        saved = self.source.read_bytes()
        self.source.write_bytes(saved.replace(b'input_text',b'output_text')+record("错误来源").encode())
        first = cli.gaps(self.project,"first",repair=True)
        self.assertEqual(first["chats"][1]["state"], "unavailable")
        self.assertFalse(list(cli.search(self.db,"错误来源")))
        self.source.write_bytes(saved+(record("完整行")+record("最后一行")[:-1]).encode())
        second = cli.gaps(self.project,"first",repair=True)
        self.assertEqual(second["chats"][1]["state"], "incomplete")
        self.assertEqual(second["chats"][1]["added"],1)
        with self.source.open("ab") as f:
            f.write(b"\n")
        self.assertEqual(cli.gaps(self.project,"first",repair=True)["chats"][1]["added"],1)
        self.assertTrue(cli.gaps(self.project,"first")["ok"])

    def test_capture_rechecks_binding_after_waiting(self):
        self.accept(self.prepare()["code"])
        with self.source.open("a") as f:
            f.write(record("并发消息"))
        with self.assertRaisesRegex(ValueError,"ownership changed"):
            ingest(self.db,self.source,"first",root=self.project,binding=("first",True))
        self.assertEqual(drafts.stats(self.db)["pending"],0)

    def test_assistant_tail_does_not_chase_itself(self):
        info = self.prepare()
        with self.source.open("a") as stream:
            stream.write(record("交接准备中", "assistant"))
        again = self.prepare()
        self.assertEqual(again["code"], info["code"])
        self.assertEqual(again["pending_assistant"], 1)
        with self.source.open("a") as stream:
            stream.write(record("交接就绪", "assistant"))
        result = self.accept(info["code"])
        self.assertEqual(result["pending_after_snapshot"], 2)
        self.assertEqual(result["pending_user_messages"], 0)
        self.assertEqual(drafts.stats(self.db)["reviewed"], 1)

    def test_correction_after_invitation_forces_review_and_rotation(self):
        info = self.prepare()
        with self.source.open("a") as stream:
            stream.write(record("缓存改用远端"))
        with self.assertRaisesRegex(ValueError, "Source changed"):
            self.accept(info["code"])
        self.assertEqual(desktop.route(self.project, "next"), "next")
        with patch.object(drafts, "launch") as spawn:
            held = self.prepare()
            self.assertEqual(held["state"], "pending")
            self.assertEqual(held["pending_users"], 1)
            self.assertNotIn("code", held)
            self.assertNotIn("缓存改用远端", str(held))
            spawn.assert_not_called()
            self.prepare(start=True)
            spawn.assert_called_once()
        self.review(update=True)
        new = self.prepare()
        self.assertNotEqual(info["code"], new["code"])
        with self.assertRaises(ValueError):
            self.accept(info["code"])
        self.assertIn("缓存改用远端", self.accept(new["code"])["handoff"])

    def test_rejects_changed_revision_even_if_text_unchanged(self):
        info = self.prepare()
        with self.source.open("a") as stream:
            stream.write(record("采用本地缓存"))
        ingest(self.db, self.source)
        self.review(update=True)
        with self.assertRaisesRegex(ValueError, "Source changed"):
            self.accept(info["code"])
        self.assertEqual(desktop.route(self.project, "first"), "first")

    def test_revocation_expiry_and_foreign_project(self):
        info = self.prepare()
        other = self.root / "other"
        other.mkdir()
        project.configure(other, "init")
        with self.assertRaises(ValueError):
            self.accept(info["code"], root=other)
        self.assertTrue(transfer.cancel(self.project)["revoked"])
        with self.assertRaises(ValueError):
            self.accept(info["code"])
        new = self.prepare()
        with patch("time.time", return_value=new["expires"]+1):
            with self.assertRaisesRegex(ValueError, "expired"):
                self.accept(new["code"])
            self.assertNotEqual(self.prepare()["code"], new["code"])

    def test_disable_revokes_outstanding_transfers(self):
        info = self.prepare()
        project.configure(self.project, "disable")
        project.configure(self.project, "enable")
        with self.assertRaisesRegex(ValueError, "expired"):
            self.accept(info["code"])
        self.assertEqual(transfer.status(self.project)["state"], "idle")

    def test_start_review_uses_frozen_range(self):
        with self.source.open("a") as stream:
            stream.write(record("缓存策略改用文件"))
        pending = self.prepare()
        with self.source.open("a") as stream:
            stream.write(record("准备接力", "assistant"))
        with patch.object(project, "spawn_worker") as spawn:
            current = self.prepare(start=True)
            spawn.assert_called_once()
        self.assertEqual(current["draft"]["through"], pending["cutoff"])
        self.assertEqual(current["draft"]["pending"], 2)

    def test_live_destination_checked_even_without_index(self):
        info = self.prepare()
        with self.assertRaisesRegex(ValueError, "fresh"):
            self.accept(info["code"], "first")
        self.chat("other", "这是另一项任务")
        with self.assertRaisesRegex(ValueError, "fresh"):
            self.accept(info["code"], "other")
        with self.dest.open("a") as stream:
            stream.write(record("已有其他要求"))
        with self.assertRaisesRegex(ValueError, "fresh"):
            self.accept(info["code"])
        self.chat("next", "新对话", self.root)
        with self.assertRaisesRegex(ValueError, "different project"):
            self.accept(info["code"])
        self.assertEqual(desktop.route(self.project, "first"), "first")

    def test_corrupt_or_partial_source_and_tampering_fail_closed(self):
        info = self.prepare()
        old = self.source.read_text()
        self.source.write_text(old+record("临时更正")[:-1])
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.accept(info["code"])
        self.source.write_text(old.replace("input_text", "output_text"))
        with self.assertRaisesRegex(ValueError, "changed"):
            self.accept(info["code"])
        self.source.write_text(old)
        Path(info["snapshot"]).write_text("modified")
        with self.assertRaisesRegex(ValueError, "unmodified"):
            self.accept(info["code"])
        self.assertEqual(desktop.route(self.project, "next"), "next")

    def test_pending_draft_does_not_start_second_worker(self):
        with self.source.open("a") as stream:
            stream.write(record("缓存改用远端"))
        self.prepare()
        ticket = drafts.reserve(self.db)
        with patch.object(drafts, "launch") as start:
            self.assertEqual(self.prepare(start=True)["action"], "wait")
            drafts.run(self.db, self.project, ticket, lambda _: [])
            self.assertEqual(self.prepare(start=True)["action"], "inspect")
            start.assert_not_called()
        self.assertEqual(drafts.stats(self.db)["reviewed"], 1)

    def test_successive_handoffs_only_current_window_can_issue(self):
        self.accept(self.prepare()["code"])
        with self.dest.open("a") as stream:
            stream.write(record("缓存策略改用内存"))
        self.assertEqual(self.prepare("next")["state"], "pending")
        self.review(update=True)
        info = self.prepare("next")
        self.chat("third", info["prompt"])
        self.assertEqual(self.accept(info["code"], "third")["state"], "accepted")
        with self.assertRaises(ValueError):
            desktop.route(self.project, "next")
        self.assertEqual(desktop.route(self.project, "third"), "first")

    def test_migrates_old_bindings_without_losing_another_task(self):
        with closing(sqlite3.connect(desktop.registry(self.project))) as db, db:
            db.execute("CREATE TABLE bindings(session TEXT PRIMARY KEY, task TEXT, active INTEGER)")
            db.execute("INSERT INTO bindings VALUES('unrelated','existing',1)")
        self.accept(self.prepare()["code"])
        self.assertEqual(desktop.route(self.project, "unrelated"), "existing")
