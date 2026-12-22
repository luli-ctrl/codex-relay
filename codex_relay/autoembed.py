"""Optional new-message indexing, authorized for one chat in one task."""
import re
import secrets
import time

from . import desktop, embedding, project, semantic, embedding_client as sf

LEASE = 120
# Best effort only. Check the whole message before chunking, including decoded quotes.
_PRIVATE = re.compile(
    r"(?i)\[redacted\]|https?://|@|/(?:users|home|private|var|tmp)/|"
    r"[a-z]:\\|(?<!\d)\d{10,}(?!\d)|[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}|"
    r"(?:api[_ -]?key|password|secret|token|密码|密钥)\s*[:=：]|-----BEGIN .*PRIVATE KEY"
)


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS auto_embed(
            slot INTEGER PRIMARY KEY CHECK(slot=1), session TEXT, epoch INTEGER, role TEXT,
            model TEXT, cursor INTEGER, through INTEGER, ticket TEXT, started INTEGER,
            error TEXT, added INTEGER, skipped INTEGER);
        CREATE TABLE IF NOT EXISTS embed_destination(
            slot INTEGER PRIMARY KEY CHECK(slot=1), fingerprint TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS embed_baseline(digest BLOB PRIMARY KEY) WITHOUT ROWID;
    """)


def _authorized(db, root, model):
    target = embedding.resolve(root, model)
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='embed_destination'").fetchone()
    row = db.execute("SELECT fingerprint FROM embed_destination").fetchone() if exists else None
    # Existing grants before rc10 were restricted to a single provider.
    expected = row[0] if row else sf.endpoint(model).profile
    if target.profile != expected:
        raise ValueError("Embedding configuration changed. Disable and re-enable to confirm.")
    return target


def enable(db, root, session, role, model, check):
    target = model if isinstance(model, sf.Endpoint) else embedding.resolve(root, model)
    cfg = project.settings(root)
    if not cfg.get("enabled"):
        raise ValueError("Enable project capture first.")
    with db:
        db.execute("BEGIN IMMEDIATE")
        if status(db, root, desktop.route(root, session), session)["enabled"]:
            raise ValueError("Already enabled. Turn auto-embed off before changing the scope.")
        if check(root)["state"] != "current":
            raise ValueError("Current transcript not verified. Run relay sync and try again.")
        source = db.execute("SELECT line FROM sources WHERE session=?", (session,)).fetchone()
        if not source:
            raise ValueError("Run relay sync in this chat first.")
        # Even a later exact repeat of an unindexed historical passage stays local.
        db.execute("DELETE FROM embed_baseline")
        db.executemany("INSERT OR IGNORE INTO embed_baseline VALUES(?)",
                       ((digest,) for digest, _, _ in semantic._passages(db)))
        db.execute("CREATE TABLE IF NOT EXISTS embed_destination("
                   "slot INTEGER PRIMARY KEY CHECK(slot=1), fingerprint TEXT NOT NULL)")
        db.execute("INSERT OR REPLACE INTO embed_destination VALUES(1,?)", (target.profile,))
        db.execute("""INSERT OR REPLACE INTO auto_embed VALUES(
                   1,?,?,?,?,?,NULL,NULL,NULL,NULL,0,0)""",
                   (session, cfg.get("embed_epoch", 0), role, target.model, source[0]))


def disable(db):
    with db:
        db.execute("DELETE FROM auto_embed")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='embed_destination'").fetchone():
            db.execute("DELETE FROM embed_destination")
        db.execute("DELETE FROM embed_baseline")


def status(db, root, task, session=None):
    row = db.execute("""SELECT session,epoch,role,model,cursor,ticket,started,
                        error,added,skipped FROM auto_embed""").fetchone()
    if not row:
        return dict(enabled=False, state="off")
    owner, epoch, role, model, cursor, ticket, started, error, added, skipped = row
    cfg = project.settings(root)
    if (not cfg.get("enabled") or epoch != cfg.get("embed_epoch", 0)
            or (session is not None and session != owner)):
        return dict(enabled=False, state="off")
    try:
        if desktop.route(root, owner) != task:
            return dict(enabled=False, state="off")
    except ValueError:
        return dict(enabled=False, state="off")
    state = "idle"
    if error:
        state = "failed"
    elif ticket:
        state = "expired" if time.time() - started > LEASE else "running"
    try:
        _authorized(db, root, model)
    except (ValueError, OSError):
        state = "changed"
    pending, = db.execute("SELECT count(*) FROM messages WHERE session=? AND line>?",
                          (owner, cursor)).fetchone()
    return dict(enabled=True, state=state, role=role, model=model, added=added,
                skipped_messages=skipped, pending_messages=pending, error=error)


def retry(db, root, task, session):
    with db:
        db.execute("BEGIN IMMEDIATE")
        if status(db, root, task, session)["state"] not in ("failed", "expired"):
            raise ValueError("Only a failed or expired job can be retried.")
        db.execute("UPDATE auto_embed SET ticket=NULL, error=NULL")


def _finish(db, ticket, *, cursor=None, added=0, skipped=0, error=None):
    with db:
        db.execute("""UPDATE auto_embed SET ticket=NULL,error=?,cursor=coalesce(?,cursor),
                      added=added+?,skipped=skipped+? WHERE ticket=?""",
                   (error, cursor, added, skipped, ticket))


def launch(db, root, task, session):
    if not db.execute("SELECT 1 FROM auto_embed WHERE session=?", (session,)).fetchone():
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        info = status(db, root, task, session)
        if info["state"] != "idle" or not info["pending_messages"]:
            return
        ticket = secrets.token_hex(16)
        db.execute("""UPDATE auto_embed SET ticket=?,started=?,
                   through=(SELECT max(line) FROM messages WHERE session=?)""",
                   (ticket, int(time.time()), session))
    try:
        project.spawn_worker(root, task, "_embed_worker", ticket)
    except OSError as exc:
        _finish(db, ticket, error=type(exc).__name__)


def eligible_parts(parts):
    return bool(parts) and not any(_PRIVATE.search(sf.redact(part.get(k, "")))
                                   for part in parts for k in ("text", "selection"))


def _next_batch(db, session, role, model, cursor, through):
    pending = {}
    skipped = 0
    indexed = semantic.has_index(db)
    profile = semantic._profile(model)
    rows = db.execute("""SELECT rowid,line,role,body FROM messages
                         WHERE session=? AND line>? AND line<=? ORDER BY line""",
                      (session, cursor, through))
    for row, line, speaker, body in rows:
        if role != "all" and role != speaker:
            cursor = line
            continue
        parts = semantic._parts(row, speaker, body)
        if not eligible_parts(parts):
            skipped += 1
            cursor = line
            continue
        for digest, passage, _ in semantic.chunks(row, session, line, speaker, parts):
            if digest in pending:
                continue
            if db.execute("SELECT 1 FROM embed_baseline WHERE digest=?", (digest,)).fetchone():
                continue
            if indexed and db.execute("SELECT 1 FROM embeddings WHERE profile=? AND digest=?",
                                      (profile, digest)).fetchone():
                continue
            if len(pending) == model.batch_size:
                # A long message may span batches. Revisit it using the committed cache.
                return list(pending.items()), cursor, skipped
            pending[digest] = passage
        cursor = line
    return list(pending.items()), cursor, skipped


def run(db, root, task, ticket):
    try:
        row = db.execute("""SELECT session,role,model,cursor,through FROM auto_embed
                            WHERE ticket=?""", (ticket,)).fetchone()
        if not row:
            return
        target = _authorized(db, root, row[2])
        batch, cursor, skipped = _next_batch(db, row[0], row[1], target, row[3], row[4])
        if (status(db, root, task, row[0])["state"] != "running" or
                not db.execute("SELECT 1 FROM auto_embed WHERE ticket=?", (ticket,)).fetchone()):
            return
        if batch:
            semantic.store_batch(db, target, batch)
        _finish(db, ticket, cursor=cursor, added=len(batch), skipped=skipped)
    except Exception as exc:
        # Never store provider bodies, local paths, credentials or transcript excerpts.
        _finish(db, ticket, error=type(exc).__name__)
