"""Project-local storage. A conversation starts its own task unless explicitly joined."""
import json
import os
from pathlib import Path
import re


def task_name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,127}", value):
        raise ValueError("Use a lowercase task ID (letters, digits, _ or -), up to 128 characters")
    if re.fullmatch(r"con|prn|aux|nul|com[1-9]|lpt[1-9]", value):
        raise ValueError("Reserved task ID")
    return value


def choose_task(task=None, transcript=None):
    if task is not None:
        return task_name(task)
    if transcript is not None:
        with open(transcript, "rb") as src:
            meta = json.loads(src.readline())
        if meta["type"] != "session_meta":
            raise ValueError("Expected Codex session_meta")
        return task_name(meta["payload"]["id"])
    thread = os.environ.get("CODEX_THREAD_ID")
    if not thread:
        raise ValueError("No current chat. Pass --task with the ID printed by ingest.")
    return task_name(thread)


def private_root(project, create=False):
    project = Path(project).resolve(strict=True)
    if not project.is_dir():
        raise ValueError("Expected a project directory")
    root = project / ".codex-relay"
    if root.is_symlink():
        raise ValueError(f"Refusing symlink in project storage: {root}")
    if create:
        root.mkdir(mode=0o700, exist_ok=True)
        ignore = root / ".gitignore"
        try:
            with ignore.open("x", encoding="utf8") as stream:
                stream.write("*\n")
        except FileExistsError:
            if ignore.is_symlink() or ignore.read_text(encoding="utf8").strip() != "*":
                raise ValueError(f"Expected a private storage directory with '*' in {ignore}")
    return root


def database_path(project, task, create=False):
    task = task_name(task)
    root = private_root(project, create)
    folder = root / "tasks" / task
    for path in (folder.parent, folder):
        if path.is_symlink():
            raise ValueError(f"Refusing symlink in project storage: {path}")
        if create:
            path.mkdir(mode=0o700, exist_ok=True)
    db = folder / "messages.sqlite"
    if db.is_symlink():
        raise ValueError("Refusing a symlinked task database")
    return db
