"""Project-only skill installation and explicit desktop conversation handoffs."""
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3

from . import handoff, storage


# Allow upgrading only unmodified files from previously distributed packages.
_PREVIOUS_SKILLS = {
    "4df7ca7c5d9a5c81262b6ef4134a03cb6f59ff84ac8e2283a1bef7cc1f241e76",
    "f7b7dc02c8b20415e43d5c95efb0f5d4eef8d63b282f5d561ed25d9ff35176d1",
    "98b659f7cb67b7900b22f89e90dd4e3bb07b7bb8c9348dd5055c1c648fe7a808",
    "1ef1d61e4845a5fff25e4412d656db8ea62fb234cf8b1fb4cf40b7c58fa664aa",
    "3ff94576f512bc7e956dc463c1a4e9fba556a098095c9e99279bf91a18e7c84b",
    "48102c42a9b9de4ecc04533fa003ace11530f643a28acf3497afe1358027b969",
    "bf72af7f62cd22c691a1d48ceb6cf034bfb06a89a3dc0de97e9f6da3218a4015",
}


def install_skill(root, *, upgrade=False):
    src = Path(__file__).parent/"skills/codex-relay"
    dest = root/".agents/skills/codex-relay"
    for path in (root/".agents", dest.parent, dest, dest/"agents"):
        if path.is_symlink():
            raise ValueError(f"Refusing a symlink in skill path: {path}")
        path.mkdir(mode=0o700, exist_ok=True)
    paths = ("SKILL.md", "agents/openai.yaml")
    replace = set()
    for name in paths:
        target = dest/name
        if target.is_symlink() or (target.exists() and target.read_bytes() != (src/name).read_bytes()):
            if (upgrade and name == "SKILL.md" and not target.is_symlink()
                    and hashlib.sha256(target.read_bytes()).hexdigest() in _PREVIOUS_SKILLS):
                replace.add(name)
                continue
            raise ValueError(f"Existing skill differs. Preserve or move it before installing: {target}")
    for name in paths:
        if name in replace:
            import tempfile
            with tempfile.NamedTemporaryFile(dir=dest, delete=False) as f:
                f.write((src/name).read_bytes())
            Path(f.name).replace(dest/name)
        elif not (dest/name).exists():
            with (dest/name).open("xb") as f:
                f.write((src/name).read_bytes())
    return dest


def registry(root):
    path = storage.private_root(root)/"bindings.sqlite"
    if path.is_symlink():
        raise ValueError("Refusing a symlinked conversation registry")
    return path


def binding(root, session):
    """Read the task and ownership without granting inactive chats write access."""
    path = registry(root)
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as db:
            row = db.execute("SELECT task,active FROM bindings WHERE session=?", (session,)).fetchone()
            if row:
                return storage.task_name(row[0]), bool(row[1])
    return session, True


def route(root, session):
    """Only the active conversation can work on the main review stream."""
    task, active = binding(root, session)
    if not active:
        raise ValueError("Conversation handed off. Use relay search or relay gaps to inspect local history.")
    return task


def snapshot(db, folder, only=None):
    return save_snapshot(folder, handoff.render(db, only), topic=bool(only))


def save_snapshot(folder, text, *, topic=False):
    prefix = "topic" if topic else "handoff"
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


def setup_registry(bindings):
    bindings.executescript("""
        CREATE TABLE IF NOT EXISTS bindings(
            session TEXT PRIMARY KEY, task TEXT NOT NULL, active INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS topics(
            code TEXT PRIMARY KEY, parent TEXT, identity TEXT, baseline TEXT, expires INTEGER);
        CREATE TABLE IF NOT EXISTS topic_openers(
            code TEXT PRIMARY KEY, owner TEXT NOT NULL, prompt TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS drop_topic_opener AFTER DELETE ON topics
            BEGIN DELETE FROM topic_openers WHERE code=OLD.code; END;
        CREATE TABLE IF NOT EXISTS children(child TEXT PRIMARY KEY, parent TEXT);
        CREATE TABLE IF NOT EXISTS transfers(
            task TEXT PRIMARY KEY, owner TEXT NOT NULL, cutoff INTEGER NOT NULL,
            expires INTEGER NOT NULL, code TEXT UNIQUE, reviewed INTEGER, filename TEXT);
    """)


def revoke_transfers(root):
    path = registry(root)
    if path.is_file():
        with closing(sqlite3.connect(path)) as bindings, bindings:
            if bindings.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='transfers'").fetchone():
                bindings.execute("DELETE FROM transfers")
            if bindings.execute("SELECT 1 FROM sqlite_master WHERE name='topics'").fetchone():
                bindings.execute("DELETE FROM topics")


def check_destination(root, bindings, session, task, connect):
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
    return bool(existing)


def bind(bindings, task, session):
    bindings.execute("INSERT OR IGNORE INTO bindings VALUES(?,?,0)", (task, task))
    bindings.execute("UPDATE bindings SET active=0 WHERE task=?", (task,))
    bindings.execute("INSERT OR REPLACE INTO bindings VALUES(?,?,1)", (session, task))
    bindings.execute("DELETE FROM transfers WHERE task=?", (task,))


def resume(root, path, connect):
    """Only an explicit request to resume a full, current snapshot can transfer ownership."""
    session = storage.choose_task()
    task = _snapshot_database(root, path).parent.name
    with closing(sqlite3.connect(registry(root))) as bindings, bindings:
        setup_registry(bindings)
        bindings.execute("BEGIN IMMEDIATE")
        existing = check_destination(root, bindings, session, task, connect)
        report = preview(root, path)
        if not existing and session != task and report["pending_user_messages"]:
            raise ValueError("New user input after snapshot. Review it in the source chat first.")
        if not existing:
            bind(bindings, task, session)
    return report
