import json
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from codex_relay import semantic, embedding_client as sf
from codex_relay.cli import connect, ingest, lookup, search
from test_relay import record


def direction(n):
    return [float(i == n) for i in range(sf.DIM)]


def fake(texts, model, query=False):
    return [direction(0 if any(word in text for word in ("撤销", "退货", "退款")) else 1)
            for text in texts]


class Semantic(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"example.jsonl"
        self.path.write_text('{"type":"session_meta","payload":{"id":"demo"}}\n')
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)

    def add(self, body, role="user"):
        with self.path.open("a") as stream:
            stream.write(record(body, role))
        ingest(self.db, self.path)

    def test_auto_role_prioritizes_without_losing_other_speaker(self):
        self.add("我当初要求退款")
        for i in range(35):
            self.add(f"退款测试结果 {i}", "assistant")
        with patch.object(sf, "encode", side_effect=fake) as encoder:
            semantic.build(self.db, send=True)
            encoder.reset_mock()
            hits, _ = lookup(self.db, "用户要求退货", hybrid=True)
            encoder.assert_called_once()
            self.assertEqual(hits[0]["role"], "user")
            self.assertEqual(hits[1]["role"], "assistant")
            self.assertEqual(hits[0]["preferred_role"], "user")
            hits, _ = lookup(self.db, "退款测试结果", hybrid=True)
            self.assertEqual(hits[0]["preferred_role"], "assistant")
            self.assertIn("user", [h["role"] for h in hits])
            for role in ("user", "assistant"):
                hits, _ = lookup(self.db, "用户要求退货", role, hybrid=True)
                self.assertTrue(hits and all(h["role"] == role for h in hits))
                self.assertNotIn("preferred_role", hits[0])
            hits, _ = lookup(self.db, "用户要求退货", "all", hybrid=True)
            self.assertNotIn("preferred_role", hits[0])
            hits, _ = lookup(self.db, "退货", hybrid=True)
            self.assertNotIn("preferred_role", hits[0])

    def test_auto_role_local_and_fallback(self):
        self.add("需求")
        for i in range(15):
            self.add(f"需求讨论 {i}", "assistant")
        with patch.object(sf, "encode") as encoder:
            self.assertEqual(lookup(self.db, "需求")[0][0]["role"], "assistant")
            hits, warning = lookup(self.db, "需求", "auto")
            self.assertEqual(hits[0]["role"], "user")
            self.assertIsNone(warning)
            self.assertEqual(lookup(self.db, "需求", hybrid=True)[0], hits)
            encoder.assert_not_called()
        with patch.object(sf, "encode", side_effect=fake):
            semantic.build(self.db, send=True)
        with patch.object(sf, "encode", side_effect=sf.EmbeddingError("offline")):
            self.assertEqual(lookup(self.db, "需求", hybrid=True)[0], hits)
        self.assertEqual(semantic.preferred_role("What did I approve?"), "user")
        self.assertEqual(semantic.preferred_role("how many tests passed?"), "assistant")
        self.assertEqual(semantic.preferred_role("用户要求加哪些测试？"), "user")

    def test_local_default_and_empty_index(self):
        self.add("撤销订单")
        with patch.object(sf, "encode") as encoder:
            self.assertEqual(semantic.build(self.db)["remaining"], 1)
            hits = list(search(self.db, "订单"))
            result, warning = semantic.hybrid(self.db, "订单", hits)
            self.assertTrue(warning)
            self.assertEqual(hits, result)
            encoder.assert_not_called()

    def test_incremental_role_scope_and_hybrid(self):
        self.add("撤销订单")
        self.add("撤销订单")
        self.add("退款入口", "assistant")
        self.add("颜色主题")
        with patch.object(sf, "encode", side_effect=fake) as encoder:
            report = semantic.build(self.db, send=True, role="user")
            self.assertEqual(report["added"], 2)
            self.assertEqual(semantic.build(self.db, send=True, role="user")["added"], 0)
            encoder.assert_called_once()
            result, warning = semantic.hybrid(self.db, "退货", [], role="user")
            self.assertFalse(warning)
            self.assertEqual(result[0]["excerpt"], "撤销订单")
            self.assertTrue(all(item["role"] == "user" for item in result))
            self.assertEqual(encoder.call_args.args[0], ["退货"])
            self.assertTrue(encoder.call_args.kwargs["query"])
            result, warning = semantic.hybrid(self.db, "订单", list(search(self.db, "订单")))
            self.assertIn("Partial", warning)
            self.assertEqual(result[0]["via"], ["keyword", "semantic"])
            self.assertEqual(len(result), 3)
            self.assertEqual(semantic.build(self.db, send=True)["added"], 1)
            self.assertEqual(semantic.build(self.db, sf.MODELS[1])["remaining"], 3)

    def test_long_text_limits_and_index_isolation(self):
        self.add("甲"*810+"撤销订单")
        with patch.object(sf, "encode", side_effect=fake):
            self.assertEqual(semantic.build(self.db, send=True, limit=1)["remaining"], 1)
            self.assertEqual(semantic.build(self.db, send=True)["added"], 1)
            hits, _ = semantic.hybrid(self.db, "退货", [])
            self.assertEqual(len(hits), 1)
            self.assertIn("撤销订单", hits[0]["excerpt"])
        other = connect(":memory:")
        self.addCleanup(other.close)
        with patch.object(sf, "encode") as encoder:
            self.assertEqual(semantic.hybrid(other, "退货", [])[0], [])
            self.assertEqual(semantic.hybrid(self.db, "退货", [], model=sf.MODELS[1])[0], [])
            encoder.assert_not_called()

    def test_preserves_annotation_attribution(self):
        data = [{"text": "撤销订单", "annotation": "暂缓"}, {"text":"配色", "annotation":"采用"}]
        self.add("# Response annotations:\n<response-annotations>"+json.dumps(data)
                 +"</response-annotations>\n## My request:\n")
        with patch.object(sf, "encode", side_effect=fake):
            semantic.build(self.db, send=True)
            hits, _ = semantic.hybrid(self.db, "退货", [])
            self.assertEqual(hits[0]["excerpt"], "暂缓")
            self.assertEqual(hits[0]["selection_excerpt"], "撤销订单")
            self.assertEqual(hits[0]["source"], "1.1")

    def test_batch_failure_resumes_and_query_falls_back(self):
        for i in range(sf.BATCH+1):
            self.add(f"订单{i}")
        failure = sf.EmbeddingError("HTTP 402")
        with patch.object(sf, "encode", side_effect=[[direction(0)]*sf.BATCH, failure]):
            with self.assertRaises(sf.EmbeddingError):
                semantic.build(self.db, send=True)
        self.assertEqual(semantic.build(self.db)["remaining"], 1)
        with patch.object(sf, "encode", side_effect=failure):
            hits = list(search(self.db, "订单"))
            result, warning = semantic.hybrid(self.db, "订单", hits)
            self.assertEqual(hits, result)
            self.assertIn("402", warning)

    def test_credentials_removed_before_storage_and_splitting(self):
        token = "pk-"+"X"*48
        self.add("甲"*790+token+"已过期")
        self.assertNotIn(token, self.db.execute("SELECT body FROM messages").fetchone()[0])
        with patch.object(sf, "encode", side_effect=fake) as encoder:
            semantic.build(self.db, send=True)
            self.assertNotIn("X"*8, str(encoder.call_args))
            self.assertIn("[REDACTED]", str(encoder.call_args))


class Provider(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, SILICONFLOW_API_KEY="example-token")
        self.env.start()
        self.addCleanup(self.env.stop)
        http = patch("http.client.HTTPSConnection")
        self.connection = http.start().return_value
        self.addCleanup(http.stop)
        self.response = self.connection.getresponse.return_value
        self.response.status = 200

    def test_response_order_and_request(self):
        self.response.read.return_value = json.dumps(dict(data=[
            dict(index=1, embedding=direction(1)), dict(index=0, embedding=direction(0))]))
        result = sf.encode(["example-token", "写入"], query=True)
        self.assertEqual(result[0], direction(0))
        request = self.connection.request.call_args
        self.assertEqual(request.args, ("POST", "/v1/embeddings"))
        body = json.loads(request.kwargs["body"])
        self.assertEqual(body["dimensions"], sf.DIM)
        self.assertIn("Instruct:", body["input"][0])
        self.assertNotIn("example-token", str(body))
        sf.encode(["甲", "乙"], "BAAI/bge-m3")
        body = json.loads(self.connection.request.call_args.kwargs["body"])
        self.assertNotIn("dimensions", body)
        self.assertEqual(body["input"], ["甲", "乙"])

    def test_http_errors_do_not_echo_credentials_or_content(self):
        self.response.status = 402
        self.response.read.return_value = b"example-token"
        with self.assertRaisesRegex(sf.EmbeddingError, "402") as raised:
            sf.encode(["private"])
        self.assertNotIn("example-token", str(raised.exception))
        self.response.read.assert_not_called()
        self.connection.close.assert_called_once()

    def test_invalid_values_and_batch(self):
        for v in ([], [0]*sf.DIM, [math.nan]*sf.DIM, [True]*sf.DIM, [math.inf]*sf.DIM):
            with self.assertRaises(sf.EmbeddingError):
                sf.unit(v)
        row = dict(index=0, embedding=direction(0))
        for data in ([row], [row, row], [row, dict(row, index=3)]):
            self.response.read.return_value = json.dumps(dict(data=data))
            with self.assertRaises(sf.EmbeddingError):
                sf.encode(["甲", "乙"])
