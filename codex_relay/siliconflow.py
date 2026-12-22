"""Opt-in text embeddings, with no configurable credential destination or redirects."""
import http.client
import json
import math
import os
import re

HOST = "api.siliconflow.cn"
DEFAULT_MODEL = "Qwen/Qwen3-Embedding-4B"
MODELS = (DEFAULT_MODEL, "Qwen/Qwen3-Embedding-8B", "Qwen/Qwen3-Embedding-0.6B",
          "BAAI/bge-m3")
DIM = 1024
BATCH = 8
INSTRUCTION = ("Instruct: Given a question about a software project, retrieve conversation "
               "passages that answer it, including decisions, constraints and corrections.\nQuery: ")
_TOKEN = re.compile(r"(?i)(?<![a-z0-9])(?:pk-|sk-|gh[pousr]_|github_pat_)[a-z0-9_-]{20,}"
                    r"|\bBearer[ \t]+[a-z0-9._~+/-]{12,}=*")


def key_present():
    return bool(os.environ.get("SILICONFLOW_API_KEY", "").strip())


def redact(text):
    return _TOKEN.sub("[REDACTED]", text)


class EmbeddingError(RuntimeError):
    pass


class MissingKey(EmbeddingError):
    pass


def unit(values):
    if (not isinstance(values, list) or len(values) != DIM or
            any(type(v) not in (int, float) for v in values)):
        raise EmbeddingError("Invalid embedding dimensions or values.")
    try:
        norm = math.hypot(*values)
    except OverflowError:
        raise EmbeddingError("Invalid embedding scale.") from None
    if not math.isfinite(norm) or norm == 0:
        raise EmbeddingError("Non-finite or empty embedding.")
    return [v / norm for v in values]


def encode(texts, model=DEFAULT_MODEL, *, query=False):
    if model not in MODELS or not 1 <= len(texts) <= BATCH:
        raise EmbeddingError("Invalid model or batch size.")
    key = os.environ.get("SILICONFLOW_API_KEY", "").strip()
    if not key:
        raise MissingKey("Set SILICONFLOW_API_KEY for this process.")
    prefix = INSTRUCTION if query and model.startswith("Qwen/") else ""
    inputs = [prefix + redact(t).replace(key, "[REDACTED]") for t in texts]
    payload = dict(model=model, input=inputs, encoding_format="float")
    if model.startswith("Qwen/"):
        payload["dimensions"] = DIM
    connection = http.client.HTTPSConnection(HOST, timeout=20)
    try:
        connection.request("POST", "/v1/embeddings", body=json.dumps(payload).encode(),
                           headers={"Content-Type": "application/json", "Authorization": "Bearer "+key})
        response = connection.getresponse()
        if response.status != 200:
            hint = {401: "check credentials", 402: "insufficient balance",
                    403: "access denied", 429: "rate limited"}.get(response.status, "request failed")
            raise EmbeddingError(f"SiliconFlow HTTP {response.status}: {hint}.")
        result = json.loads(response.read(2_000_000))
        if result.get("model", model) != model:
            raise EmbeddingError("Unexpected embedding model.")
        rows = result["data"]
        if not isinstance(rows, list) or len(rows) != len(inputs):
            raise EmbeddingError("Incomplete embedding batch.")
        ordered = [None] * len(inputs)
        for row in rows:
            i = row["index"]
            if type(i) is not int or not 0 <= i < len(inputs) or ordered[i] is not None:
                raise EmbeddingError("Invalid embedding index.")
            ordered[i] = unit(row["embedding"])
        return ordered
    except (OSError, http.client.HTTPException, ValueError, KeyError, AttributeError, TypeError):
        # No credentials, provider body, or user content in CLI errors.
        raise EmbeddingError("SiliconFlow connection or response error.") from None
    finally:
        connection.close()
