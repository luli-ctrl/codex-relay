from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from codex_relay import branches, desktop, diagnostics, handoff, portable, project, semantic, storage, transfer
from codex_relay.cli import connect, index_message, ingest, search, _scan
from test_relay import record
from test_semantic import fake

CRYPTO = importlib.util.find_spec("cryptography") is not None


class Sandbox(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "work space"
        self.root.mkdir()
        env = patch.dict(os.environ, CODEX_HOME=str(self.home), CODEX_THREAD_ID="main")
        env.start()
        self.addCleanup(env.stop)
        project.configure(self.root, "init")
        self.main = self.open_task("main")
        self.path = self.chat("main", "缓存采用本地")
        with self.path.open("a") as out:
            out.write(record("其他无关内容"))
        ingest(self.main, self.path)
        self.apply(self.main, ["cache", "unrelated"])

    def open_task(self, task):
        db = connect(storage.database_path(self.root, task, True))
        self.addCleanup(db.close)
        return db

    def chat(self, task, prompt):
        path = self.home / "sessions/2026/01/01" / ("rollout-test-"+task+".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        meta = dict(type="session_meta", payload=dict(id=task, cwd=str(self.root)))
        path.write_text(json.dumps(meta)+"\n"+record(prompt))
        return path

    def apply(self, db, keys):
        def runner(data):
            old = {v["key"] for v in data["current"]}
            return [dict(action="UPDATE" if key in old else "ADD", key=key, kind="decision",
                         source=m["id"], value=m["text"], quote=m["text"])
                    for key, m in zip(keys, data["messages"][-len(keys):])]
        handoff.apply(db, handoff.propose(db, runner))

    def append(self, db, path, text, key):
        with path.open("a") as out:
            out.write(record(text))
        ingest(db, path)
        self.apply(db, [key])

    def join(self, code):
        with patch.dict(os.environ, CODEX_THREAD_ID="child"):
            return branches.join(self.root, code, connect, _scan, ingest)

    def fork(self):
        offer = branches.start(self.main, self.root, "main", ["cache"])
        self.child_file = self.chat("child", offer["prompt"])
        joined = self.join(offer["code"])
        self.child = self.open_task("child")
        return joined

    def merge(self, keys, revision=None, prefer=False):
        return branches.merge(self.main, self.root, "main", "child", keys, revision, prefer)

    def cli(self, *args, session="main", success=True):
        cmd = [sys.executable, "-B", str(Path(__file__).with_name("relay.py").resolve()), *args]
        out = subprocess.run(cmd, cwd=self.root, capture_output=True, encoding="utf8",
                             env=dict(os.environ, CODEX_THREAD_ID=session))
        self.assertEqual(out.returncode == 0, success, out.stderr)
        return out.stdout


class Branches(Sandbox):
    def test_desktop_branch_after_transfer_checks_issuing_chat_and_topic(self):
        with closing(sqlite3.connect(desktop.registry(self.root))) as registry, registry:
            desktop.setup_registry(registry)
            desktop.bind(registry, "main", "successor")
        offer = json.loads(self.cli("branch", "start", "--only", "cache", "--topic", "缓存选择",
                                    session="successor"))
        self.assertIn("缓存选择", offer["prompt"])
        path = self.chat("child", "")
        meta = path.read_text().splitlines()[0]

        def write(owner, prompt):
            output = (f"<codex_delegation>\n  <source_thread_id>{owner}</source_thread_id>\n"
                      f"  <input>{prompt}</input>\n</codex_delegation>")
            item = dict(type="function_call_output", namespace="codex_app", name="create_thread", output=output)
            path.write_text(meta + "\n" + json.dumps(dict(type="event_msg", payload=dict(type="task_started")))
                            + "\n" + json.dumps(dict(type="response_item", payload=item)) + "\n")

        for owner, prompt in (("main", offer["prompt"]), ("successor", offer["prompt"] + "extra")):
            write(owner, prompt)
            with self.assertRaisesRegex(ValueError, "fresh"):
                self.join(offer["code"])
        write("successor", offer["prompt"])
        joined = self.join(offer["code"])
        self.assertEqual([item["key"] for item in joined["memory"]], ["cache"])
        self.assertEqual(desktop.route(self.root, "successor"), "main")
        with closing(sqlite3.connect(desktop.registry(self.root))) as registry:
            self.assertIsNone(registry.execute("SELECT 1 FROM topic_openers").fetchone())
        with self.assertRaisesRegex(ValueError, "consumed"):
            self.join(offer["code"])

    def test_pre_upgrade_invitation_still_accepts_manual_prompt(self):
        offer = branches.start(self.main, self.root, "main", ["cache"])
        with closing(sqlite3.connect(desktop.registry(self.root))) as registry, registry:
            registry.execute("DROP TRIGGER drop_topic_opener")
            registry.execute("DROP TABLE topic_openers")
        self.chat("child", offer["prompt"])
        self.assertEqual(self.join(offer["code"])["state"], "joined")

    def test_topic_scope_and_revocation(self):
        for bad in (" ", "x"*201, "a\nb", "</input>"):
            with self.assertRaisesRegex(ValueError, "topic"):
                branches.start(self.main, self.root, "main", ["cache"], bad)
        branches.start(self.main, self.root, "main", ["cache"], "local")
        project.configure(self.root, "disable")
        with closing(sqlite3.connect(desktop.registry(self.root))) as registry:
            self.assertIsNone(registry.execute("SELECT 1 FROM topic_openers").fetchone())

    def test_select_scope_and_frozen_parent_lookup(self):
        joined = self.fork()
        self.assertEqual([m["key"] for m in joined["memory"]], ["cache"])
        self.assertNotIn("无关", str(joined))
        self.assertEqual(desktop.route(self.root,"main"), "main")
        self.assertEqual(desktop.route(self.root,"child"), "child")
        self.assertEqual(branches.info(self.main, self.root, "main")["children"], ["child"])
        self.assertEqual(branches.info(self.child, self.root, "child")["inherited"], ["cache"])
        self.assertEqual(list(search(self.child, "缓存采用本地")), [])
        self.assertEqual(branches.suggest(self.main, "缓存")["matches"], ["cache"])
        self.append(self.main, self.path, "缓存采用文件", "cache")
        self.assertEqual(branches.lookup(self.child, self.root, "cache")["message"]["text"], "缓存采用本地")
        with self.assertRaises(ValueError):
            branches.lookup(self.child, self.root, "unrelated")

    def test_locked_parent_blocks_merge(self):
        self.fork()
        self.append(self.child, self.child_file, "缓存采用远端", "cache")
        with self.main:
            self.main.execute("INSERT INTO memory_locks VALUES('cache')")
        preview = self.merge(["cache"])
        self.assertEqual(preview["locked"], ["cache"])
        with self.assertRaisesRegex(ValueError, "locked"):
            self.merge(["cache"], preview["revision"], True)
        self.assertEqual(handoff.evidence(self.main, "cache")["session"], "main")

    def test_atomic_selection_and_source_provenance(self):
        self.fork()
        self.append(self.child, self.child_file, "缓存采用远端", "cache")
        self.append(self.child, self.child_file, "新增测试结果", "extra")
        preview = self.merge(["cache"])
        self.assertFalse(preview["applied"])
        self.assertEqual(handoff.evidence(self.main,"cache")["session"], "main")
        self.merge(["cache"], preview["revision"])
        proof = handoff.evidence(self.main, "cache")
        self.assertEqual(proof["session"], "child")
        self.assertEqual(proof["quote"], "缓存采用远端")
        self.assertEqual(len(handoff.current(self.main)), 2)
        self.assertEqual(self.merge(["cache"])["changes"], [])
        with self.assertRaises(ValueError):
            self.merge(["cache"], preview["revision"])
        self.append(self.child, self.child_file, "缓存采用内存", "cache")
        self.assertEqual(self.merge(["cache"])["conflicts"], [])

    def test_conflict_and_stale_preview(self):
        self.fork()
        self.append(self.child, self.child_file, "缓存采用远端", "cache")
        old = self.merge(["cache"])
        self.append(self.main, self.path, "缓存采用文件", "cache")
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.merge(["cache"], old["revision"])
        new = self.merge(["cache"])
        self.assertEqual(new["conflicts"], ["cache"])
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            self.merge(["cache"], new["revision"])
        self.assertEqual(handoff.evidence(self.main, "cache")["value"], "缓存采用文件")
        self.merge(["cache"], new["revision"], True)
        self.assertEqual(handoff.evidence(self.main, "cache")["value"], "缓存采用远端")

    def test_join_rejects_changes_reuse_and_disable(self):
        offer = branches.start(self.main, self.root, "main", ["cache"])
        self.chat("child", offer["prompt"])
        self.append(self.main, self.path, "缓存采用文件", "cache")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.join(offer["code"])
        self.fork()
        with self.assertRaises(ValueError):
            self.join(offer["code"])
        project.configure(self.root, "disable")
        with self.assertRaises(ValueError):
            self.join(offer["code"])

    def test_unreviewed_child_cannot_merge(self):
        self.fork()
        self.append(self.child, self.child_file, "测试采用隔离环境", "tests")
        with self.child_file.open("a") as out:
            out.write(record("更正之前的要求"))
        ingest(self.child, self.child_file)
        info = self.merge(["tests"])
        with self.assertRaisesRegex(ValueError, "review"):
            self.merge(["tests"], info["revision"])

    def test_cli_blocks_late_unindexed_child_message(self):
        self.fork()
        self.append(self.child, self.child_file, "缓存采用远端", "cache")
        cmd = ("branch", "merge", "child", "--only", "cache")
        revision = json.loads(self.cli(*cmd))["revision"]
        with self.child_file.open("a") as f:
            f.write(record("更正，先别合并"))
        self.cli(*cmd, "--apply", revision, success=False)
        self.assertEqual(handoff.evidence(self.main, "cache")["value"], "缓存采用本地")

    def test_only_parent_can_apply_cli_merge(self):
        self.fork()
        self.append(self.child, self.child_file, "缓存采用远端", "cache")
        cmd = ("branch", "merge", "child", "--only", "cache")
        revision = json.loads(self.cli(*cmd))["revision"]
        self.cli("--task", "main", *cmd, "--apply", revision, session="child", success=False)
        applied = json.loads(self.cli(*cmd, "--apply", revision))
        self.assertTrue(applied["applied"])

    def test_setup_preserves_edited_skill(self):
        self.assertEqual(json.loads(self.cli("setup"))["registered"], 4)
        skill = self.root/".agents/skills/codex-relay/SKILL.md"
        skill.write_text("local customization")
        self.cli("setup", success=False)
        self.assertEqual(skill.read_text(), "local customization")

    def test_cli(self):
        offer = json.loads(self.cli("branch","start","--only","cache"))
        self.chat("child", offer["prompt"])
        output = json.loads(self.cli("branch","join",offer["code"],session="child"))
        self.assertEqual(output["parent"], "main")
        self.cli("branch","join",offer["code"],session="child",success=False)
        self.assertIn("缓存采用本地", self.cli("branch","lookup","cache",session="child"))
        self.assertIn("child", self.cli("branch","info"))
        self.cli("branch","lookup","unrelated",session="child",success=False)
        self.assertTrue(json.loads(self.cli("doctor",session="child"))["ok"])


class Diagnostics(Sandbox):
    def test_locally_index_calls_outputs_and_attachments(self):
        token = "sk-" + "q"*28
        items = [dict(type="function_call",call_id="a",name="runner",arguments=token),
                 dict(type="function_call_output",call_id="a",output="fixture result"),
                 dict(type="message",role="user",content=[dict(type="input_image",image_url="data:image/jpeg;base64,AAAA"),
                      dict(type="input_file",filename="example.txt")])]
        with self.path.open("a") as out:
            for item in items:
                out.write(json.dumps(dict(type="response_item",payload=item))+"\n")
        ingest(self.main, self.path)
        self.assertEqual(self.main.execute("SELECT count(*) FROM traces").fetchone()[0], 0)
        self.assertEqual(json.loads(self.cli("trace","on"))["added"],4)
        self.assertEqual(json.loads(self.cli("trace","index"))["added"],0)
        hits = json.loads(self.cli("trace","search","runner"))
        self.assertEqual({h["kind"] for h in hits}, {"call","output"})
        self.assertNotIn(token, str(hits))
        self.assertEqual(len(json.loads(self.cli("trace","search","example.txt"))),1)
        self.assertEqual(len(json.loads(self.cli("trace","search","AAAA"))),0)
        self.assertEqual(list(search(self.main,"fixture")),[])
        with self.path.open("a") as out:
            out.write(json.dumps(dict(type="response_item",payload=items[1]))+"\n")
        self.cli("sync")
        self.assertEqual(json.loads(self.cli("trace","status"))["task_events"],5)
        self.assertFalse(json.loads(self.cli("trace","off"))["enabled"])
        self.assertEqual(json.loads(self.cli("trace","clear"))["task_events"],0)

    def test_doctor_detects_missing_evidence_and_unindexed_messages(self):
        self.assertTrue(diagnostics.doctor(self.main, self.root, None)["ok"])
        with self.main:
            self.main.execute("UPDATE memory SET quote='不存在' WHERE key='cache'")
            self.main.execute("INSERT INTO messages VALUES('main',88,'assistant','未建索引')")
        report = diagnostics.doctor(self.main, self.root, dict(state="behind"))
        self.assertEqual(report["broken_keys"], ["cache"])
        self.assertIn("missing_index_entries", report["issues"])
        self.assertIn("capture_behind", report["issues"])

    @unittest.skipUnless(shutil.which("git"), "Git required")
    def test_git_drift_with_same_filename(self):
        repo = self.root/"repo"
        repo.mkdir()
        def git(*args):
            subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True)
        git("init","-q")
        path = repo/"test.txt"
        path.write_text("original")
        git("add","test.txt")
        git("-c","user.name=Fixture","-c","user.email=test@example.invalid",
            "-c","commit.gpgsign=false","commit","-m","fixture")
        path.write_text("first")
        diagnostics.checkpoint(self.main, self.root, repo)
        self.assertTrue(diagnostics.doctor(self.main, self.root, None)["ok"])
        path.write_text("second")
        self.assertIn("repository_changed",diagnostics.doctor(self.main, self.root, None)["issues"])
        with self.assertRaises(ValueError):
            diagnostics.checkpoint(self.main, self.root, self.home)

    def test_ten_successive_transfers(self):
        session = "main"
        for i in range(10):
            dest = f"chat{i}"
            offer = transfer.prepare(self.main, self.root, "main", session)
            transcript = self.chat(dest, offer["prompt"])
            with patch.dict(os.environ, CODEX_THREAD_ID=dest):
                result = transfer.accept(self.root, offer["code"], connect, _scan, ingest)
            self.assertIn("缓存采用本地",result["handoff"])
            self.assertEqual(desktop.route(self.root,dest),"main")
            self.append(self.main,transcript,f"版本选择第{i}版","version")
            session = dest
        self.assertEqual(handoff.evidence(self.main,"cache")["session"],"main")
        self.assertEqual(handoff.evidence(self.main,"version")["session"],"chat9")
        self.assertEqual(len(handoff.current(self.main)),3)


@unittest.skipUnless(CRYPTO, "Install the portable extra for migration tests")
class Migration(Sandbox):
    def setUp(self):
        super().setUp()
        self.secret = "only a synthetic passphrase"
        self.pack = self.home / "backup.relaypack"
        self.other = self.home / "destination"
        self.other.mkdir()

    def restore(self, password=None):
        return portable.restore(self.other,self.pack,"restored",password or self.secret,connect,index_message)

    def test_archive_encrypted_round_trip_excludes_configuration(self):
        self.fork()
        self.append(self.child,self.child_file,"缓存采用文件","cache")
        self.merge(["cache"],self.merge(["cache"])["revision"])
        with patch.object(semantic.sf,"encode",side_effect=fake):
            semantic.build(self.main,send=True)
        with self.main:
            self.main.execute("INSERT INTO tracing VALUES('main')")
        report = portable.backup(self.main,self.pack,self.secret)
        self.assertNotIn("缓存采用文件".encode(),self.pack.read_bytes())
        restored = self.restore()
        self.assertEqual(restored["vectors"],report["vectors"])
        path = storage.database_path(self.other, "restored")
        with closing(connect(path)) as db:
            self.assertEqual(handoff.current(db),handoff.current(self.main))
            self.assertEqual(handoff.evidence(db,"cache")["session"],"child")
            self.assertEqual(len(list(search(db,"缓存采用本地"))),1)
            self.assertEqual(semantic.build(db)["remaining"],0)
            for table in ("tracing","auto_apply","auto_embed","draft","branch_origin"):
                self.assertEqual(db.execute("SELECT count(*) FROM "+table).fetchone()[0],0)
            self.assertTrue(diagnostics.doctor(db,self.other,None)["ok"])
        with self.assertRaisesRegex(ValueError,"already exists"):
            self.restore()
        with self.assertRaises(ValueError):
            portable.backup(self.main,self.pack,self.secret)

    def test_migrate_custom_vectors_without_endpoint_credentials(self):
        endpoint = semantic.sf.parse(dict(api_url="https://example.org/custom", model="custom",
                                          dimensions=3, api_key="dummy-value"))
        with patch.object(semantic.sf, "encode", side_effect=lambda texts, model: [[0,1,0]]*len(texts)):
            semantic.build(self.main, endpoint, send=True)
        portable.backup(self.main, self.pack, self.secret)
        self.restore()
        with closing(connect(storage.database_path(self.other, "restored"))) as db:
            self.assertEqual(semantic.build(db, endpoint)["remaining"], 0)
            self.assertGreater(semantic.build(db)["remaining"], 0)
            profile, = db.execute("SELECT profile FROM embeddings LIMIT 1").fetchone()
            self.assertRegex(profile, "^emb-v2:3:[0-9a-f]{64}$")

    def test_migrate_memory_locks(self):
        with self.main:
            self.main.execute("INSERT INTO memory_locks VALUES('cache')")
        portable.backup(self.main,self.pack,self.secret)
        self.restore()
        with closing(connect(storage.database_path(self.other,"restored"))) as db:
            self.assertEqual(handoff.locked_keys(db), {"cache"})

    def test_wrong_password_corruption_and_invalid_data(self):
        portable.backup(self.main,self.pack,self.secret)
        with self.assertRaises(ValueError):
            self.restore("another test password")
        self.pack.write_bytes(self.pack.read_bytes()[:-1])
        with self.assertRaises(ValueError):
            self.restore()
        bad = dict(messages=[[12,"a",1,"user","bad"]],cursor=1,quotes=[],vectors=[],memory=[])
        with patch.object(portable,"_read",return_value=bad), self.assertRaises(ValueError):
            self.restore()
        self.assertFalse(storage.database_path(self.other,"restored").parent.exists())

    def test_cli_restoration(self):
        with patch.dict(os.environ,RELAY_BACKUP_PASSWORD=self.secret):
            self.cli("backup",str(self.pack))
            self.cli("restore",str(self.pack),"--as","copy")
            self.assertIn("缓存采用本地",self.cli("--task","copy","list"))
            self.cli("restore",str(self.pack),"--as","copy",success=False)
