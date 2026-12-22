import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from codex_relay import cli, embedding, project, embedding_client as sf, storage, ui
from test_relay import record
from test_semantic import fake


class EmbeddingSettings(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.config = self.root / embedding.CONFIG
        self.env = patch.dict(os.environ, SILICONFLOW_API_KEY="sample-credential", CODEX_THREAD_ID="demo",
                              CODEX_HOME=str(self.root))
        self.env.start()
        self.addCleanup(self.env.stop)
        self.http = patch("http.client.HTTPSConnection", side_effect=AssertionError("Unexpected API request"))
        self.http.start()
        self.addCleanup(self.http.stop)
        project.configure(self.root, "init")
        path = self.root / "sessions/2026/01/01/rollout-test-demo.jsonl"
        path.parent.mkdir(parents=True)
        meta = dict(type="session_meta", payload=dict(id="demo", cwd=str(self.root)))
        path.write_text(json.dumps(meta)+"\n"+record("退款方案"), encoding="utf8")
        with contextlib.closing(cli.connect(storage.database_path(self.root, "demo", True))) as db:
            cli.ingest(db, path)

    def command(self, *args, error=False):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["relay", "--project", str(self.root), *args]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            if error:
                with self.assertRaises(SystemExit) as raised:
                    cli.main()
                self.assertEqual(raised.exception.code, 2)
            else:
                cli.main()
        self.assertNotIn("sample-credential", out.getvalue()+err.getvalue())
        return out.getvalue()

    def browser(self, action="settings", **extra):
        return ui.dispatch(self.root, None, dict(action=action, task="demo", **extra))

    def test_setup_and_legacy_fallback_are_safe(self):
        self.assertEqual(json.loads(self.config.read_text()), embedding.document(sf.DEFAULT_MODEL))
        self.config.unlink()
        report = json.loads(self.command("embedding", "status"))
        self.assertTrue(report["key_present"])
        self.assertEqual(report["model"], sf.DEFAULT_MODEL)
        self.assertFalse(self.config.exists())
        with patch.dict(os.environ, SILICONFLOW_API_KEY="  "):
            self.assertFalse(self.browser()["key_present"])
            self.assertFalse(json.loads(self.command("embedding"))["key_present"])
        self.command("embedding", "set", "--model", "BAAI/bge-m3")
        self.command("setup")
        self.assertEqual(self.browser()["default_model"], "BAAI/bge-m3")
        self.assertNotIn("sample-credential", self.config.read_text())
        other = self.root / "other"
        other.mkdir()
        project.configure(other, "init")
        self.assertEqual(embedding.default_model(other), sf.DEFAULT_MODEL)

    def test_project_default_index_and_query_with_explicit_override(self):
        model = "BAAI/bge-m3"
        self.command("embedding", "set", "--model", model)
        self.assertEqual(json.loads(self.command("embed"))["model"], model)
        with patch.object(sf, "encode", side_effect=fake) as provider:
            self.command("embed", "--send")
            self.assertEqual(provider.call_args.args[1].model, model)
            self.command("search", "退货", "--hybrid")
            provider.assert_called_with(["退货"], embedding.resolve(self.root), query=True)
            self.assertEqual(provider.call_count, 2)
        self.assertEqual(json.loads(self.command("embed", "--model", sf.DEFAULT_MODEL))["remaining"], 1)
        self.assertEqual(json.loads(self.command("embed"))["remaining"], 0)

    def test_file_update_does_not_change_active_model_or_enable_uploads(self):
        initial = self.browser()
        self.assertNotIn("sample-credential", str(initial))
        params = dict(feature="embed", enabled=True, role="user", model=sf.DEFAULT_MODEL,
                      owner=initial["owner"], revision=initial["revision"], confirm=True, send=True)
        self.command("embedding", "set", "--model", "BAAI/bge-m3")
        with self.assertRaises(ValueError):
            self.browser("configure", **params)
        self.assertFalse(self.browser()["embed"]["enabled"])
        active = json.loads(self.command("auto-embed", "on", "--role", "user", "--send"))
        self.assertEqual(active["model"], "BAAI/bge-m3")
        self.command("embedding", "set", "--model", sf.DEFAULT_MODEL)
        self.assertEqual(self.browser()["embed"]["model"], active["model"])

    def test_reject_unsafe_settings_preserve_keyword_search(self):
        for value in ("broken", '{"provider":"other","model":"BAAI/bge-m3"}',
                      '{"provider":"siliconflow","model":"unknown"}',
                      '{"provider":"siliconflow","model":"BAAI/bge-m3","key":"sample-credential"}'):
            self.config.write_text(value)
            self.command("embedding", error=True)
            self.command("embedding", "set", "--model", sf.DEFAULT_MODEL, error=True)
            self.assertEqual(self.config.read_text(), value)
            self.assertIsNone(self.browser()["default_model"])
            self.assertIn("退款", self.command("search", "退款"))

    def test_last_hook_and_current_process_are_distinct(self):
        self.assertIsNone(self.browser()["last_hook_key_present"])
        event = dict(hook_event_name="Stop", cwd=str(self.root), session_id="demo")
        with patch.dict(os.environ, SILICONFLOW_API_KEY=""):
            project.capture(self.root, event, cli.connect, cli.ingest)
        status = json.loads(self.command("embedding"))
        self.assertTrue(status["key_present"])
        self.assertFalse(status["last_hook_key_present"])
        project.capture(self.root, event, cli.connect, cli.ingest)
        self.assertTrue(self.browser()["last_hook_key_present"])
        log = (self.config.parent / "last-capture.json").read_text()
        self.assertNotIn("sample-credential", log)

    def test_probe_only_sends_a_constant_after_confirmation(self):
        with patch.object(sf, "encode", side_effect=fake) as provider:
            self.command("embedding", "test", error=True)
            self.command("embedding", "status", "--send", error=True)
            self.command("embedding", "set", "--model", sf.DEFAULT_MODEL, "--send", error=True)
            provider.assert_not_called()
            self.assertTrue(json.loads(self.command("embedding", "test", "--send"))["verified"])
            provider.assert_called_once_with([embedding.PROBE], embedding.resolve(self.root))
        with patch.dict(os.environ, SILICONFLOW_API_KEY=""):
            self.command("embedding", "test", "--send", error=True)

    def test_legacy_upgrade_and_explicit_model_override(self):
        self.config.write_text(json.dumps(dict(provider="siliconflow", model=sf.DEFAULT_MODEL)))
        self.assertEqual(embedding.resolve(self.root).profile,
                         "siliconflow:Qwen/Qwen3-Embedding-4B:1024:passages-v1")
        self.command("setup")
        self.assertEqual(json.loads(self.config.read_text()), embedding.document())
        data = dict(api_url="https://example.org/api/embed", api_key="sample-credential",
                    model="my-model", dimensions=3, extra_body=dict(custom=True))
        project.save(self.config, data)
        self.command("setup")
        self.assertEqual(json.loads(self.config.read_text()), data)
        self.command("embedding", "set", "--model", "custom/name")
        self.assertEqual(json.loads(self.config.read_text()), dict(data, model="custom/name"))
        self.assertEqual(json.loads(self.command("embed", "--model", "other"))["model"], "other")

    def test_custom_endpoint_end_to_end(self):
        from http.server import HTTPServer, BaseHTTPRequestHandler
        import threading
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, self.headers, data))
                rows = [dict(index=i, embedding=[0, 3, 4]) for i in range(len(data["input"]))]
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"data": rows[::-1]}).encode())

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        data = dict(api_url=base+"/deployment/v2?version=hidden", api_key="local-example",
                    model="custom/model", dimensions=3, batch_size=1, send_dimensions=True,
                    document_prefix="passage: ", query_prefix="query: ", timeout_seconds=9,
                    extra_body={"truncate": True}, extra_headers={"X-Team": "demo-header"})
        project.save(self.config, data)
        info = self.browser()
        self.assertEqual(info["origin"], base)
        self.assertEqual(info["dimensions"], 3)
        for value in ["hidden", "local-example", "demo-header"]:
            self.assertNotIn(value, str(info)+self.command("embedding")+repr(embedding.resolve(self.root)))
        self.assertEqual(json.loads(self.command("embed"))["dimensions"], 3)
        self.assertEqual(requests, [])
        self.assertTrue(json.loads(self.command("embedding", "test", "--send"))["verified"])
        self.assertEqual(requests[0][2]["input"], ["passage: "+embedding.PROBE])
        self.assertEqual(json.loads(self.command("embed", "--send"))["added"], 1)
        self.assertIn("退款", self.command("search", "退货", "--hybrid"))
        self.assertEqual(requests[1][2]["input"], ["passage: 退款方案"])
        self.assertEqual(requests[2][2]["input"], ["query: 退货"])
        for path, headers, body in requests:
            self.assertEqual(path, "/deployment/v2?version=hidden")
            self.assertEqual(headers["Authorization"], "Bearer local-example")
            self.assertEqual(headers["X-Team"], "demo-header")
            self.assertEqual((body["model"], body["dimensions"], body["truncate"]), ("custom/model", 3, True))
        project.save(self.config, dict(data, api_key="new-example", timeout_seconds=5))
        self.assertEqual(json.loads(self.command("embed"))["remaining"], 0)
        for change in (dict(dimensions=4), dict(model="new"), dict(api_url=base+"/other"),
                       dict(extra_body={}), dict(document_prefix="")):
            project.save(self.config, dict(data, **change))
            self.assertEqual(json.loads(self.command("embed"))["remaining"], 1)
        self.assertEqual(len(requests), 3)

    def test_no_implicit_key_forwarding_and_wrong_dimensions(self):
        data = dict(api_url="https://example.org/v1/embeddings", model="self-hosted", dimensions=3)
        project.save(self.config, data)
        self.assertFalse(self.browser()["key_present"])
        with patch("http.client.HTTPSConnection") as http:
            conn = http.return_value
            res = conn.getresponse.return_value
            res.status = 200
            res.read.return_value = b'{"data":[{"embedding":[1,0]}]}'
            self.command("embed", "--send", error=True)
            self.assertEqual(json.loads(self.command("embed"))["remaining"], 1)
            self.assertNotIn("Authorization", conn.request.call_args.kwargs["headers"])
            self.assertNotIn("dimensions", json.loads(conn.request.call_args.kwargs["body"]))
            res.status = 302
            self.command("embedding", "test", "--send", error=True)
            self.assertEqual(conn.request.call_count, 2)

    def test_bad_options_and_changed_destination(self):
        data = dict(api_url="https://example.org/embed", model="text-v2", dimensions=3)
        for change in (dict(dimensions=0), dict(batch_size=True), dict(timeout_seconds=-1),
                       dict(api_url="file:///tmp/demo"), dict(api_url="https://user@example.org"),
                       dict(extra_body={"input": ["replaced"]}), dict(extra_headers={"Host": "invalid"}),
                       dict(extra_headers={"X-Test": "a\nb"}), dict(send_dimensions="false")):
            project.save(self.config, dict(data, **change))
            self.command("embedding", error=True)
        project.save(self.config, data)
        scope = dict(model="text-v2", role="user")
        page = self.browser("vector_preview", **scope)
        self.assertEqual(page["origin"], "https://example.org")
        project.save(self.config, dict(data, api_url="https://example.org/other"))
        with self.assertRaises(ValueError):
            self.browser("fill_vectors", **scope, revision=page["revision"],
                         selected=[page["items"][0]["digest"]], send=True)
