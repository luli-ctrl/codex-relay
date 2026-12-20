"""Incremental, task-local embeddings and reciprocal rank fusion."""
import hashlib
import heapq
import sqlite3
import struct

from . import handoff, siliconflow as sf

VECTOR = struct.Struct(f"<{sf.DIM}f")
WIDTH, OVERLAP = 800, 80


def _profile(model):
    return f"siliconflow:{model}:{sf.DIM}:passages-v1"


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
        for part in _parts(row, speaker, body):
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


def _cached(db, profile):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='embeddings'").fetchone():
        return set()
    return {d for d, in db.execute("SELECT digest FROM embeddings WHERE profile=?", (profile,))}


def build(db, model=sf.DEFAULT_MODEL, *, send=False, limit=64, role=None):
    """Only send explicit bounded batches. Committed batches survive interrupted builds."""
    if limit < 1:
        raise ValueError("Use a positive passage limit.")
    profile = _profile(model)
    cached = _cached(db, profile)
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
        db.execute("""CREATE TABLE IF NOT EXISTS embeddings(
                   profile TEXT, digest BLOB, vector BLOB NOT NULL,
                   PRIMARY KEY(profile,digest)) WITHOUT ROWID""")
        for start in range(0, len(todo), sf.BATCH):
            batch = todo[start:start+sf.BATCH]
            vectors = sf.encode([text for _, text in batch], model)
            with db:
                db.executemany("INSERT OR REPLACE INTO embeddings VALUES(?,?,?)",
                               [(profile, digest, VECTOR.pack(*v))
                                for (digest, _), v in zip(batch, vectors)])
            added += len(batch)
    return dict(model=model, dimensions=sf.DIM, role=role, dry_run=not send,
                unique_passages=len(seen), batch_passages=len(todo),
                batch_chars=sum(len(t) for _, t in todo), added=added,
                remaining=len(seen-cached)-added)


def _identity(hit):
    return hit["session"], hit["line"], hit.get("source", "")


def hybrid(db, query, lexical, role=None, model=sf.DEFAULT_MODEL, limit=10):
    """The query is the only outbound input. Missing passages are never auto-sent."""
    profile = _profile(model)
    cached = _cached(db, profile)
    if not cached:
        return lexical[:limit], "No matching vector index. Using local keyword search."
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
                vector = VECTOR.unpack(blob)
                scores[digest] = sum(a*b for a, b in zip(q, vector))
            ident = _identity(hit)
            if ident not in matches or matches[ident][0] < scores[digest]:
                matches[ident] = (scores[digest], hit)
    except (sf.EmbeddingError, sqlite3.Error, struct.error) as error:
        reason = str(error) if isinstance(error, sf.EmbeddingError) else "Invalid local vector index."
        return lexical[:limit], reason + " Using local keyword search."
    if not matches:
        return lexical[:limit], "No vectors for this scope. Using local keyword search."
    ranked = heapq.nlargest(3*limit, matches.values(), key=lambda pair: pair[0])
    fused, hits = {}, {}
    for label, items in (("keyword", lexical), ("semantic", [hit for _, hit in ranked])):
        for rank, hit in enumerate(items, 1):
            ident = _identity(hit)
            entry = hits.setdefault(ident, dict(hit, via=[]))
            entry["via"].append(label)
            fused[ident] = fused.get(ident, 0) + 1/(60+rank)
    ordered = sorted(hits, key=fused.get, reverse=True)
    warning = f"Partial vector index: {missing} passages missing." if missing else None
    return [hits[k] for k in ordered[:limit]], warning
