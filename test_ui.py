from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from codex_relay import branches, cli, desktop, drafts, handoff, storage, ui
from test_relay import record
from test_review import op


class Browser(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "sample project"
        self.root.mkdir()
        self.db = cli.connect(storage.database_path(self.root, "main", True))
        self.addCleanup(self.db.close)
        self.text = "记忆存储采用本地数据库"
        self.add(self.text)
        handoff.apply(self.db, handoff.propose(self.db, lambda data: [op(self.text)]))

    def add(self, *lines, session="original"):
        path = self.root / (session + ".jsonl")
        if not path.exists():
            path.write_text(json.dumps(dict(type="session_meta", payload=dict(id=session))) + "\n")
        with path.open("a") as f:
            for text in lines:
                f.write(record(text))
        cli.ingest(self.db, path)

    def call(self, action, task="main", **params):
        return ui.dispatch(self.root, None, dict(action=action, task=task, **params))

    def draft(self, action="UPDATE"):
        text = "记忆存储改用文件"
        self.add(text)
        ticket = drafts.reserve(self.db)
        drafts.run(self.db, self.root, ticket, lambda data: [op(text, "2", action=action)])
        result = self.call("proposal")
        return {k: result[k] for k in ("ticket", "revision")}

    def test_registry_branches_and_evidence(self):
        with closing(sqlite3.connect(desktop.registry(self.root))) as db, db:
            desktop.setup_registry(db)
            db.executescript("""
                INSERT INTO bindings VALUES('original','main',0);
                INSERT INTO bindings VALUES('new','main',1);
                INSERT INTO children VALUES('side','main');
            """)
        self.add("另一个聊天", session="new")
        with closing(cli.connect(storage.database_path(self.root, "side", True))) as child, child:
            branches._copy(child, self.db, handoff.current(self.db)[0])
            child.execute("INSERT INTO branch_origin VALUES(1,'main','identity',?)",
                          (json.dumps(dict(storage={})),))
        for session in ("original", "new"):
            with patch.dict(os.environ, CODEX_THREAD_ID=session):
                self.assertEqual(self.call("catalog")["selected"], "main")
        overview = self.call("overview")
        self.assertEqual(overview["children"], ["side"])
        self.assertEqual([c["active"] for c in overview["chats"]], [True, False])
        self.assertEqual(self.call("overview", "side")["inherited"], ["storage"])
        self.assertTrue(self.call("evidence", "side", key="storage")["quote_only"])
        self.assertEqual(self.call("evidence", key="storage")["message"]["text"], self.text)
        self.assertFalse(self.call("history", "side")["messages"])

    def test_history_cursor_chat_focus_annotation_and_fts(self):
        self.add(*["序号 "+str(i) for i in range(30)])
        self.add('# Response annotations:\n<response-annotations>[{"text":"旧方案",'
                 '"annotation":"我的回复"}]</response-annotations>', session="new")
        self.assertEqual(len(self.call("history", session="original", focus=8)["messages"]), 5)
        page = self.call("history", pending=True)
        self.assertEqual(len(page["messages"]), 20)
        tail = self.call("history", pending=True, before=page["before"])
        self.assertEqual(len(tail["messages"]), 11)
        self.assertIsNone(tail["before"])
        self.assertFalse(self.call("history", query="旧方案", session="original")["messages"])
        part = self.call("history", query="旧方案")["messages"][0]["parts"][0]
        self.assertEqual((part["selection"], part["text"]), ("旧方案", "我的回复"))

    def test_paths_read_only_and_mask(self):
        path = storage.database_path(self.root, "main")
        before = path.read_bytes()
        self.call("history")
        self.call("overview")
        self.call("proposal")
        self.assertEqual(path.read_bytes(), before)
        (path.parent.parent / "link").symlink_to(path.parent)
        for task in ("link", "../main", "missing"):
            with self.assertRaises(ValueError):
                self.call("overview", task)
        self.assertFalse(storage.database_path(self.root, "missing").exists())
        self.assertEqual(self.call("catalog")["skipped"], 1)
        self.assertEqual(ui.mask(["pk-"+"x"*32, "relay accept "+"a"*32]),
                         ["[REDACTED]", "relay accept [REDACTED]"])

    def test_stale_approval_and_duplicate(self):
        decision = self.draft()
        self.add("新的要求")
        for action in ("apply", "discard"):
            with self.assertRaises(ValueError):
                self.call(action, **decision)
        self.assertEqual(self.call("overview")["memory"][0]["value"], self.text)
        decision["revision"] = self.call("proposal")["revision"]
        self.call("apply", **decision)
        self.assertEqual(self.call("overview")["pending"], 1)
        with self.assertRaises(ValueError):
            self.call("apply", **decision)

    def test_invalid_can_only_discard(self):
        decision = self.draft("ADD")
        self.assertEqual(self.call("proposal")["state"], "invalid")
        with self.assertRaises(ValueError):
            self.call("apply", **decision)
        self.call("discard", **decision)
        self.assertEqual(self.call("overview")["pending"], 1)
        self.assertEqual(self.call("overview")["memory"][0]["value"], self.text)

    def test_http_boundary(self):
        server = ui.server(self.root)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        def request(path="/api", method="POST", **headers):
            with closing(HTTPConnection(server.authority, timeout=3)) as conn:
                conn.request(method, path, json.dumps(dict(action="catalog")) if method == "POST" else None,
                             {"Content-Type": "application/json", "Origin": "http://"+server.authority,
                              "Authorization": "Bearer "+server.token, **headers})
                response = conn.getresponse()
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                return response.status, response.read()

        for path in ui.ASSETS:
            code, body = request(path, "GET")
            self.assertEqual(code, 200)
            self.assertNotIn(server.token.encode(), body)
        self.assertEqual(request("/../messages.sqlite", "GET")[0], 404)
        for headers in (dict(Authorization=""), dict(Host="example.org"),
                        dict(Origin="https://example.org"), {"Content-Type": "text/plain"}):
            self.assertEqual(request(**headers)[0], 403)
        self.assertEqual(json.loads(request()[1])["tasks"][0]["id"], "main")

    def test_browser_and_service_versions_match(self):
        version = self.call("catalog")["version"]
        script = (Path(ui.__file__).parent / "web/app.js").read_text(encoding="utf8")
        self.assertIn(f"const uiVersion='{version}';", script)

    def test_tab_lifetimes(self):
        with ui.server(self.root) as srv, patch.object(ui.time, "monotonic") as clock:
            a, b = "a"*32, "b"*32
            clock.return_value = 0
            srv.presence("heartbeat", a)
            srv.presence("heartbeat", b)
            srv.presence("leave", a)
            clock.return_value = 60
            self.assertFalse(srv.expired())
            srv.presence("leave", b)
            clock.return_value = 70
            self.assertFalse(srv.expired())
            srv.presence("heartbeat", a)
            clock.return_value = 100
            self.assertFalse(srv.expired())
            clock.return_value = 371
            self.assertTrue(srv.expired())
            srv.presence("heartbeat", a)
            srv.presence("leave", a)
            clock.return_value = 387
            self.assertTrue(srv.expired())

    def test_stop_auth_and_release(self):
        with ui.server(self.root) as srv:
            runner = threading.Thread(target=srv.run, args=(False,), daemon=True)
            runner.start()
            try:
                for auth, status in (("", 403), ("Bearer "+srv.token, 200)):
                    with closing(HTTPConnection(srv.authority, timeout=2)) as conn:
                        conn.request("POST", "/api", '{"action":"stop"}',
                                     {"Content-Type": "application/json", "Origin": "http://"+srv.authority,
                                      "Authorization": auth})
                        self.assertEqual(conn.getresponse().status, status)
                runner.join(timeout=2)
                self.assertFalse(runner.is_alive())
            finally:
                srv.stopping.set()
                runner.join(timeout=2)
        with ui.server(self.root, port=srv.server_port):
            pass

    def test_cli_reuse_and_stop(self):
        import subprocess
        import sys
        command = [sys.executable, "-B", str(Path(__file__).parent/"relay.py"),
                   "--project", str(self.root), "ui"]
        proc = subprocess.Popen(command+["--no-open"], stdout=subprocess.PIPE)
        try:
            url = next(line.strip() for line in proc.stdout if line.startswith(b"http://127.0.0.1:"))
            second = subprocess.check_output(command+["--no-open"], timeout=6)
            self.assertTrue(url in second)
            self.assertIsNone(proc.poll())
            subprocess.check_output(command+["--stop"], timeout=8)
            self.assertEqual(proc.wait(timeout=3), 0)
            self.assertFalse(ui.runtime(self.root).with_suffix(".json").exists())
            subprocess.check_output(command+["--stop"], timeout=3)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)
            proc.stdout.close()
            ui.runtime(self.root).with_suffix(".lock").unlink(missing_ok=True)

    def test_partial_review_edit_and_reject(self):
        self.add("存储改用数据库", "搜索方案采用关键词")
        ticket = drafts.reserve(self.db)
        drafts.run(self.db, self.root, ticket, lambda _: [
            op("存储改用数据库", "2", action="UPDATE"), op("搜索方案采用关键词", "3", "search")])
        revision = self.call("proposal")["revision"]
        accepted = dict(key="storage", accept=True, value="存储采用数据库")
        rejected = dict(key="search", accept=False)
        for choices in ([accepted], [rejected, accepted], [dict(accepted, source="1"), rejected],
                        [dict(accepted, value="   "), rejected], [dict(accepted, value="x"*161), rejected]):
            with self.assertRaises(ValueError):
                self.call("apply", ticket=ticket, revision=revision, choices=choices)
            self.assertEqual(self.call("overview")["pending"], 2)
        self.call("apply", ticket=ticket, revision=revision, choices=[accepted, rejected])
        self.assertEqual(self.call("overview")["pending"], 0)
        self.assertEqual(len(handoff.current(self.db)), 1)
        evidence = handoff.evidence(self.db, "storage")
        self.assertEqual(evidence["value"], accepted["value"])
        self.assertEqual(evidence["quote"], "存储改用数据库")

    def test_protect_memory_against_stale_decisions_and_writes(self):
        old = self.draft()
        rev = self.call("overview")["memory"][0]["revision"]
        self.call("lock", key="storage", locked=True, revision=rev)
        for locked in (True, False):
            with self.assertRaises(ValueError):
                self.call("lock", key="storage", locked=locked, revision=rev)
        with self.assertRaises(ValueError):
            self.call("apply", **old)
        info = self.call("proposal")
        self.assertEqual(info["locked"], ["storage"])
        with self.assertRaises(ValueError):
            handoff.apply(self.db, info["proposal"])
        with self.assertRaises(ValueError):
            self.call("apply", ticket=old["ticket"], revision=info["revision"])
        self.assertEqual(drafts.stats(self.db)["pending"], 1)
        new = self.call("overview")["memory"][0]["revision"]
        self.call("lock", key="storage", locked=False, revision=new)
        self.call("apply", ticket=old["ticket"], revision=self.call("proposal")["revision"])
        self.assertEqual(self.call("overview")["pending"], 0)

    def test_coverage_readout_is_local(self):
        with patch.object(ui.embedding_client, "encode", side_effect=AssertionError):
            result = self.call("vectors", model=ui.embedding_client.DEFAULT_MODEL, role="user")
            self.assertEqual(result, dict(total=1, missing=1))
            self.assertFalse(self.call("settings")["extract"]["enabled"])
            with self.assertRaises(ValueError):
                self.call("vectors", model="unknown", role="user")

    def test_vector_preview_approval_scope_and_no_replay(self):
        from test_semantic import fake
        self.add("办公地址 https://example.org", "只上传明确选中的片段", "只上传明确选中的片段")
        self.add("另一个用户请求", session="second")
        scope = dict(model=ui.embedding_client.DEFAULT_MODEL,role="user")
        with patch.object(ui.embedding_client,"encode",side_effect=fake) as provider:
            page = self.call("vector_preview",**scope)
            self.assertEqual(page["available"],3)
            self.assertNotIn("example.org",str(page))
            self.assertFalse(provider.called)
            selected = page["items"][1]
            data = dict(**scope,revision=page["revision"],selected=[selected["digest"]],send=True)
            for invalid in (dict(send=False),dict(selected=[]),dict(selected=["made-up"]),
                            dict(role="all"),dict(offset=1),dict(revision="outdated"),
                            dict(selected=[selected["digest"]]*2)):
                with self.assertRaises(ValueError):
                    self.call("fill_vectors",**{**data,**invalid})
            provider.assert_not_called()
            self.assertEqual(self.call("fill_vectors",**data),dict(added=1))
            provider.assert_called_once_with(["只上传明确选中的片段"],ui.embedding.resolve(self.root))
            self.assertEqual(self.call("vectors",**scope),dict(total=4,missing=3))
            with self.assertRaises(ValueError):
                self.call("fill_vectors",**data)
            self.assertEqual(provider.call_count,1)

    def test_vector_preview_pagination_and_missing_key(self):
        self.add(*["额外样本"+str(n) for n in range(10)])
        scope = dict(model=ui.embedding_client.DEFAULT_MODEL,role="all")
        page = self.call("vector_preview",**scope,offset=8)
        self.assertEqual(len(page["items"]),3)
        with patch.dict(os.environ, SILICONFLOW_API_KEY=""):
            self.assertEqual(self.call("fill_vectors",**scope,offset=8,revision=page["revision"],
                                       selected=[page["items"][0]["digest"]],send=True),
                             dict(error="missing_key"))
        self.assertEqual(self.call("vectors",**scope),dict(total=11,missing=11))
