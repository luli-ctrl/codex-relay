import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from codex_relay import cli, embedding, project, siliconflow as sf, storage, ui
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
            self.assertEqual(provider.call_args.args[1], model)
            self.command("search", "退货", "--hybrid")
            provider.assert_called_with(["退货"], model, query=True)
            self.assertEqual(provider.call_count, 2)
        self.assertEqual(json.loads(self.command("embed", "--model", sf.DEFAULT_MODEL))["remaining"], 1)
        self.assertEqual(json.loads(self.command("embed"))["remaining"], 0)

    def test_browser_saving_does_not_change_active_grant(self):
        initial = self.browser()
        self.assertNotIn("sample-credential", str(initial))
        params = dict(feature="default_model", model="BAAI/bge-m3", owner=initial["owner"],
                      revision=initial["revision"], confirm=True)
        with self.assertRaises(ValueError):
            self.browser("configure", **dict(params, confirm=False))
        with self.assertRaises(ValueError):
            self.browser("configure", **dict(params, model="unknown"))
        self.browser("configure", **params)
        self.assertFalse(self.browser()["embed"]["enabled"])
        with self.assertRaises(ValueError):
            self.browser("configure", **dict(params, model=sf.DEFAULT_MODEL))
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
            provider.assert_called_once_with([embedding.PROBE], sf.DEFAULT_MODEL)
        with patch.dict(os.environ, SILICONFLOW_API_KEY=""):
            self.command("embedding", "test", "--send", error=True)
