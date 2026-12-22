"""Small OpenAI-compatible embeddings client. No redirects or credential discovery."""
from dataclasses import dataclass, field
import hashlib
import http.client
import json
import math
import os
import re
from urllib.parse import urlsplit

DEFAULT_URL = "https://api.siliconflow.cn/v1/embeddings"
DEFAULT_MODEL = "Qwen/Qwen3-Embedding-4B"
# Presets and cache identifiers used by earlier versions, not a model allowlist.
MODELS = (DEFAULT_MODEL, "Qwen/Qwen3-Embedding-8B", "Qwen/Qwen3-Embedding-0.6B", "BAAI/bge-m3")
DIM = 1024
MAX_DIM = 65536
BATCH = 8
INSTRUCTION = ("Instruct: Given a question about a software project, retrieve conversation "
               "passages that answer it, including decisions, constraints and corrections.\nQuery: ")
_TOKEN = re.compile(r"(?i)(?<![a-z0-9])(?:pk-|sk-|gh[pousr]_|github_pat_)[a-z0-9_-]{20,}"
                    r"|\bBearer[ \t]+[a-z0-9._~+/-]{12,}=*")


def redact(text):
    return _TOKEN.sub("[REDACTED]", text)


class EmbeddingError(RuntimeError):
    pass


class MissingKey(EmbeddingError):
    pass


def digest(values):
    return hashlib.sha256(json.dumps(values, sort_keys=True, allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class Endpoint:
    model: str
    api_url: str = field(repr=False)
    api_key: str = field(repr=False)
    dimensions: int
    send_dimensions: bool
    batch_size: int
    timeout_seconds: int
    query_prefix: str = field(repr=False)
    document_prefix: str = field(repr=False)
    extra_body: dict = field(repr=False)
    extra_headers: dict = field(repr=False)

    @property
    def origin(self):
        url = urlsplit(self.api_url)
        return url.scheme + "://" + url.netloc

    @property
    def profile(self):
        # Credentials and transport tuning do not affect vector identity.
        if (self.api_url == DEFAULT_URL and self.model in MODELS and self.dimensions == DIM
                and self.send_dimensions == self.model.startswith("Qwen/")
                and not self.document_prefix and not self.extra_body and not self.extra_headers):
            return f"siliconflow:{self.model}:{DIM}:passages-v1"
        identity = digest([self.api_url, self.model, self.dimensions, self.send_dimensions,
                           self.document_prefix, self.extra_body, self.extra_headers])
        return f"emb-v2:{self.dimensions}:{identity}"


def parse(data):
    """Only the project file can supply an endpoint or additional request parameters."""
    if set(data) - set(Endpoint.__dataclass_fields__):
        raise ValueError("Unexpected embedding option. Put provider parameters inside extra_body.")
    model, url = data.get("model"), data.get("api_url")
    if not isinstance(model, str) or not model.strip() or model != model.strip() or len(model) > 512:
        raise ValueError("Expected a non-empty embedding model.")
    if not isinstance(url, str) or not url.isascii() or re.search(r"[\x00-\x20\x7f#\\]", url):
        raise ValueError("Expected a full HTTP(S) api_url.")
    try:
        parts = urlsplit(url)
        if (parts.scheme not in ("https", "http") or not parts.hostname or parts.username is not None
                or parts.port == 0):
            raise ValueError()
    except ValueError:
        raise ValueError("Invalid embedding api_url. Use a full URL without login or fragment.") from None
    key = data.get("api_key", "")
    if not isinstance(key, str) or not key.isascii() or not key.isprintable():
        raise ValueError("Invalid api_key.")
    key = key.strip()
    if not key and url == DEFAULT_URL:
        key = os.environ.get("SILICONFLOW_API_KEY", "").strip()
    dim = data.get("dimensions")
    size = data.get("batch_size", BATCH)
    timeout = data.get("timeout_seconds", 20)
    for name, value, maximum in (("dimensions", dim, MAX_DIM), ("batch_size", size, 64),
                                 ("timeout_seconds", timeout, 90)):
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError(f"{name} must be an integer between 1 and {maximum}.")
    qwen = url == DEFAULT_URL and model.startswith("Qwen/")
    send = data.get("send_dimensions", qwen)
    query = data.get("query_prefix", INSTRUCTION if qwen else "")
    doc = data.get("document_prefix", "")
    if type(send) is not bool or not isinstance(query, str) or not isinstance(doc, str):
        raise ValueError("Expected boolean send_dimensions and string prefixes.")
    body, headers = data.get("extra_body", {}), data.get("extra_headers", {})
    if not isinstance(body, dict) or set(body) & {"model", "input", "dimensions", "encoding_format"}:
        raise ValueError("extra_body cannot replace model, input, dimensions or encoding_format.")
    if not isinstance(headers, dict):
        raise ValueError("Expected an extra_headers object.")
    reserved = {"host", "content-type", "content-length", "transfer-encoding", "connection",
                "authorization", "proxy-authorization"}
    for name, value in headers.items():
        if (not re.fullmatch(r"[A-Za-z0-9_-]+", name) or name.lower() in reserved
                or not isinstance(value, str) or not value.isascii() or not value.isprintable()):
            raise ValueError("Invalid or reserved extra_headers entry.")
        reserved.add(name.lower())
    try:
        digest(body)  # Reject non-finite numbers before any HTTP request.
    except (ValueError, RecursionError):
        raise ValueError("Invalid extra_body JSON.") from None
    return Endpoint(model, url, key, dim, send, size, timeout, query, doc, body, headers)


def endpoint(model):
    if isinstance(model, Endpoint):
        return model
    return parse(dict(api_url=DEFAULT_URL, model=model, dimensions=DIM))


def unit(values, dimensions=DIM):
    if (not isinstance(values, list) or len(values) != dimensions or
            any(type(v) not in (int, float) for v in values)):
        raise EmbeddingError(f"Expected a numeric embedding with {dimensions} dimensions.")
    try:
        norm = math.hypot(*values)
    except OverflowError:
        raise EmbeddingError("Invalid embedding scale.") from None
    if not math.isfinite(norm) or norm == 0:
        raise EmbeddingError("Non-finite or empty embedding.")
    return [v / norm for v in values]


def encode(texts, model=DEFAULT_MODEL, *, query=False):
    cfg = endpoint(model)
    if not 1 <= len(texts) <= cfg.batch_size:
        raise EmbeddingError("Invalid embedding batch size.")
    if not cfg.api_key and cfg.api_url == DEFAULT_URL:
        raise MissingKey("Fill api_key in .codex-relay/embedding.json or set SILICONFLOW_API_KEY.")
    prefix = cfg.query_prefix if query else cfg.document_prefix
    inputs = [prefix + redact(t) for t in texts]
    if cfg.api_key:
        inputs = [text.replace(cfg.api_key, "[REDACTED]") for text in inputs]
    payload = dict(cfg.extra_body, model=cfg.model, input=inputs)
    if cfg.api_url == DEFAULT_URL:
        payload["encoding_format"] = "float"
    if cfg.send_dimensions:
        payload["dimensions"] = cfg.dimensions
    headers = {"Content-Type": "application/json", **cfg.extra_headers}
    if cfg.api_key:
        headers["Authorization"] = "Bearer " + cfg.api_key
    url = urlsplit(cfg.api_url)
    target = (url.path or "/") + ("?" + url.query if url.query else "")
    transport = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    connection = transport(url.hostname, port=url.port, timeout=cfg.timeout_seconds)
    try:
        connection.request("POST", target, body=json.dumps(payload).encode(), headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            hint = {401: "check credentials", 402: "insufficient balance",
                    403: "access denied", 429: "rate limited"}.get(response.status, "request failed")
            raise EmbeddingError(f"Embedding HTTP {response.status}: {hint}.")
        limit = min(64_000_000, max(2_000_000, 40 * cfg.dimensions * len(texts)))
        result = json.loads(response.read(limit))
        if cfg.api_url == DEFAULT_URL and result.get("model", cfg.model) != cfg.model:
            raise EmbeddingError("Unexpected embedding model.")
        rows = result["data"]
        if not isinstance(rows, list) or len(rows) != len(inputs):
            raise EmbeddingError("Incomplete embedding batch.")
        ordered = [None] * len(inputs)
        indexed = any("index" in row for row in rows)
        for pos, row in enumerate(rows):
            i = row["index"] if indexed else pos
            if type(i) is not int or not 0 <= i < len(inputs) or ordered[i] is not None:
                raise EmbeddingError("Invalid embedding index.")
            ordered[i] = unit(row["embedding"], cfg.dimensions)
        return ordered
    except (OSError, http.client.HTTPException, ValueError, KeyError, AttributeError, TypeError, RecursionError):
        raise EmbeddingError("Embedding connection or response error.") from None
    finally:
        connection.close()
