"""Project-only skill installation and explicit desktop conversation handoffs."""
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3

from . import handoff, storage


def install_skill(root):
    src = Path(__file__).parent/"skills/codex-relay"
    dest = root/".agents/skills/codex-relay"
    for path in (root/".agents", dest.parent, dest, dest/"agents"):
        if path.is_symlink():
            raise ValueError(f"Refusing a symlink in skill path: {path}")
        path.mkdir(mode=0o700, exist_ok=True)
    paths = ("SKILL.md", "agents/openai.yaml")
    for name in paths:
        target = dest/name
        if target.is_symlink() or (target.exists() and target.read_bytes() != (src/name).read_bytes()):
            raise ValueError(f"Existing skill differs. Preserve or move it before installing: {target}")
    for name in paths:
        if not (dest/name).exists():
            with (dest/name).open("xb") as f:
                f.write((src/name).read_bytes())
    return dest


def registry(root):
    path = storage.private_root(root)/"bindings.sqlite"
    if path.is_symlink():
        raise ValueError("Refusing a symlinked conversation registry")
    return path


def route(root, session):
    """Previous windows stop automatic writes once a new window takes over."""
    path = registry(root)
    if not path.exists():
        return session
    with closing(sqlite3.connect(path)) as bindings:
        row = bindings.execute("SELECT task,active FROM bindings WHERE session=?", (session,)).fetchone()
        if not row:
            return session
        if not row[1]:
            raise ValueError("Conversation handed off. Use --task explicitly to inspect the prior task.")
        return row[0]


def snapshot(db, folder, only=None):
    text = handoff.render(db, only)
    prefix = "topic" if only else "handoff"
    digest = hashlib.sha256(text.encode()).hexdigest()
    output = folder/f"{prefix}-{digest[:20]}.md"
    if output.is_symlink():
        raise ValueError("Refusing linked snapshot")
    if output.exists():
        if output.read_text(encoding="utf8") != text+"\n":
            raise ValueError("Existing snapshot was modified")
    else:
        handoff.write_new(output, text)
    return output


def _snapshot_database(root, path):
    task = storage.task_name(path.parent.name)
    database = storage.database_path(root, task)
    if (path.parent != database.parent or path.is_symlink() or not path.is_file()
            or not database.is_file()):
        raise ValueError("Expected a snapshot in this project's task folder")
    return database


def preview(root, path):
    """Verify a full handoff without initializing databases or routing a chat."""
    database = _snapshot_database(root, path)
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        report = handoff.render_with_status(db, allow_pending=True)
    text = report["handoff"]
    digest = hashlib.sha256(text.encode()).hexdigest()
    if path.name != f"handoff-{digest[:20]}.md" or path.read_text(encoding="utf8") != text+"\n":
        raise ValueError("Expected an unmodified, current full snapshot")
    return dict(task=database.parent.name, **report)


def resume(root, path, connect):
    """Only an explicit request to resume a full, current snapshot can transfer ownership."""
    session = storage.choose_task()
    task = _snapshot_database(root, path).parent.name
    with closing(sqlite3.connect(registry(root))) as bindings, bindings:
        bindings.execute("""CREATE TABLE IF NOT EXISTS bindings(
                           session TEXT PRIMARY KEY, task TEXT NOT NULL, active INTEGER NOT NULL)""")
        bindings.execute("BEGIN IMMEDIATE")
        existing = bindings.execute("SELECT task,active FROM bindings WHERE session=?", (session,)).fetchone()
        if existing and existing != (task, 1):
            raise ValueError("Use a fresh conversation to resume this task")
        if not existing and session != task:
            target = storage.database_path(root, session)
            if target.exists():
                with closing(connect(target)) as db:
                    reviewed = db.execute("SELECT cursor FROM review_state").fetchone()[0]
                    prompts = db.execute("SELECT count(*) FROM messages WHERE role='user'").fetchone()[0]
                    if reviewed or prompts > 1:
                        raise ValueError("Destination already has history. Use a fresh chat.")
        report = preview(root, path)
        bindings.execute("INSERT OR IGNORE INTO bindings VALUES(?,?,0)", (task, task))
        bindings.execute("UPDATE bindings SET active=0 WHERE task=?", (task,))
        bindings.execute("INSERT OR REPLACE INTO bindings VALUES(?,?,1)", (session, task))
    return report
