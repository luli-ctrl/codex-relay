"""Incremental, task-local embeddings and reciprocal rank fusion."""
import hashlib
import heapq
import re
import sqlite3
import struct

from . import handoff, embedding_client as sf

WIDTH, OVERLAP = 800, 80


def preferred_role(query):
    """A local ranking hint, never a filter or a determination of consent."""
    text = query.casefold()
    if re.search(r"用户(?:说|提|要求|选择|希望|决定|怎么|同意|纠正)|"
                 r"我(?:们)?(?:当初|之前|最初|当时)?(?:说|提议|要求|想要|同意|选择|希望|决定|纠正)|"
                 r"\b(?:i|the user) (?:said|say|want|ask|choose|approve|decide)\w*\b", text):
        return "user"
    if re.search(r"实[验测]|测试|验证|查验|统计|多少[条个次项]|结果|进度|实现|报错|助手|"
                 r"\b(?:assistant|tests?|results?|benchmark|measured|implemented|how many)\b", text):
        return "assistant"
    if re.search(r"原话|担心|纠正|建议|同意|要求|需求|偏好|批准|用户|"
                 r"\b(?:user|requirements?|preferences?|approved|correction)\b", text):
        return "user"
    return None


def prioritize(hits, prefer, limit):
    if not prefer:
        return hits[:limit]
    first = [h for h in hits if h["role"] == prefer]
    other = [h for h in hits if h["role"] != prefer]
    cut = (limit + 1) // 2
    return (first[:cut] + other + first[cut:])[:limit]


def _profile(model):
    return sf.endpoint(model).profile


def vector_format(profile):
    if profile in {f"siliconflow:{m}:{sf.DIM}:passages-v1" for m in sf.MODELS}:
        dimensions = sf.DIM
    else:
        match = re.fullmatch(r"emb-v2:([1-9][0-9]{0,4}):[0-9a-f]{64}", profile)
        if not match or int(match[1]) > sf.MAX_DIM:
            raise ValueError("Invalid vector profile.")
        dimensions = int(match[1])
    return struct.Struct(f"<{dimensions}f")


def _parts(row, role, body):
    try:
        parts = list(handoff.split_message(row, role, body))
        if not all(isinstance(p.get(k, ""), str) for p in parts for k in ("text", "selection")):
            return []
        return parts
    except (ValueError, TypeError, KeyError, AttributeError):
        return []


def _passages(db, role=None):
    sql = "SELECT rowid,session,line,role,body FROM messages"
    if role:
        sql += " WHERE role=?"
    for row, session, line, speaker, body in db.execute(sql+" ORDER BY rowid", (role,) if role else ()):
        yield from chunks(row, session, line, speaker, _parts(row, speaker, body))


def chunks(row, session, line, speaker, parts):
    for part in parts:
        reply = sf.redact(part["text"]).strip()
        if not reply:
            continue
        selection = sf.redact(part.get("selection", "")).strip()
        context = f"引用：{selection[:200]}\n回答：" if selection else ""
        for start in range(0, len(reply), WIDTH-OVERLAP):
            text = reply[start:start+WIDTH]
            passage = context + text
            digest = hashlib.sha256(passage.encode()).digest()
            hit = dict(session=session, line=line, role=speaker, excerpt=text[:190],
                       matched_in="semantic")
            if selection:
                hit["selection_excerpt"] = selection[:190]
            if part["id"] != str(row) and speaker == "user":
                hit["source"] = part["id"]
            yield digest, passage, hit
            if start + WIDTH >= len(reply):
                break


def has_index(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='embeddings'").fetchone())


def _cached(db, profile):
    if not has_index(db):
        return set()
    return {d for d, in db.execute("SELECT digest FROM embeddings WHERE profile=?", (profile,))}


def store_batch(db, model, batch):
    """Send one bounded batch outside any transaction, then checkpoint it."""
    profile = _profile(model)
    fmt = vector_format(profile)
    vectors = sf.encode([text for _, text in batch], model)
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS embeddings(
                   profile TEXT, digest BLOB, vector BLOB NOT NULL,
                   PRIMARY KEY(profile,digest)) WITHOUT ROWID""")
        db.executemany("INSERT OR REPLACE INTO embeddings VALUES(?,?,?)",
                       [(profile, digest, fmt.pack(*v))
                        for (digest, _), v in zip(batch, vectors)])


def build(db, model=sf.DEFAULT_MODEL, *, send=False, limit=64, role=None):
    """Only send explicit bounded batches. Committed batches survive interrupted builds."""
    if limit < 1:
        raise ValueError("Use a positive passage limit.")
    cfg = sf.endpoint(model)
    cached = _cached(db, cfg.profile)
    seen = set()
    todo = []
    for digest, passage, _ in _passages(db, role):
        if digest in seen:
            continue
        seen.add(digest)
        if digest not in cached and len(todo) < limit:
            todo.append((digest, passage))
    added = 0
    if send and todo:
        for start in range(0, len(todo), cfg.batch_size):
            batch = todo[start:start+cfg.batch_size]
            store_batch(db, model, batch)
            added += len(batch)
    return dict(model=cfg.model, dimensions=cfg.dimensions, role=role, dry_run=not send,
                unique_passages=len(seen), batch_passages=len(todo),
                batch_chars=sum(len(t) for _, t in todo), added=added,
                remaining=len(seen-cached)-added)


def _identity(hit):
    return hit["session"], hit["line"], hit.get("source", "")


def hybrid(db, query, lexical, role=None, model=sf.DEFAULT_MODEL, limit=10, *, prefer=None):
    """The query is the only outbound input. Missing passages are never auto-sent."""
    profile = _profile(model)
    cached = _cached(db, profile)
    fallback = prioritize(lexical, prefer, limit)
    if not cached:
        return fallback, "No matching vector index. Using local keyword search."
    fmt = vector_format(profile)
    scores = {}
    matches = {}
    missing = 0
    q = None
    try:
        for digest, _, hit in _passages(db, role):
            if digest not in cached:
                missing += 1
                continue
            if q is None:
                q = sf.encode([query], model, query=True)[0]
            if digest not in scores:
                blob, = db.execute("SELECT vector FROM embeddings WHERE profile=? AND digest=?",
                                   (profile, digest)).fetchone()
                vector = fmt.unpack(blob)
                scores[digest] = sum(a*b for a, b in zip(q, vector))
            ident = _identity(hit)
            if ident not in matches or matches[ident][0] < scores[digest]:
                matches[ident] = (scores[digest], hit)
    except (sf.EmbeddingError, sqlite3.Error, struct.error) as error:
        reason = str(error) if isinstance(error, sf.EmbeddingError) else "Invalid local vector index."
        return fallback, reason + " Using local keyword search."
    if not matches:
        return fallback, "No vectors for this scope. Using local keyword search."
    warning = f"Partial vector index: {missing} passages missing." if missing else None
    if not prefer:
        return _fuse(lexical, matches.values(), limit), warning
    # Truncating a mixed pool first can erase all evidence from the quieter speaker.
    combined = []
    for speaker in ("user", "assistant"):
        words = [h for h in lexical if h["role"] == speaker]
        vectors = (pair for pair in matches.values() if pair[1]["role"] == speaker)
        combined.extend(_fuse(words, vectors, limit))
    return prioritize(combined, prefer, limit), warning


def _fuse(lexical, candidates, limit):
    ranked = heapq.nlargest(3*limit, candidates, key=lambda pair: pair[0])
    fused, hits = {}, {}
    for label, items in (("keyword", lexical), ("semantic", [hit for _, hit in ranked])):
        for rank, hit in enumerate(items, 1):
            ident = _identity(hit)
            entry = hits.setdefault(ident, dict(hit, via=[]))
            entry["via"].append(label)
            fused[ident] = fused.get(ident, 0) + 1/(60+rank)
    ordered = sorted(hits, key=fused.get, reverse=True)
    return [hits[k] for k in ordered[:limit]]
