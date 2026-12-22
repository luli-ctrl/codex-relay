"""Optional local tool traces and reproducible checks of task evidence."""
import hashlib
import json
from pathlib import Path
import re
import subprocess

from . import drafts, handoff, embedding_client


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS trace_sources(
            session TEXT PRIMARY KEY, pos INTEGER, line INTEGER, digest TEXT);
        CREATE TABLE IF NOT EXISTS traces(
            session TEXT, line INTEGER, kind TEXT, ref TEXT, name TEXT, body TEXT);
        CREATE INDEX IF NOT EXISTS by_call ON traces(session,ref);
        CREATE TABLE IF NOT EXISTS tracing(session TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS checkpoints(
            repo TEXT PRIMARY KEY, reviewed INTEGER, snapshot TEXT);
    """)


def _clean(text):
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False)
    text = re.sub(r"data:[^,\s]*;base64,[A-Za-z0-9+/=]+", "[inline data]", text)
    return embedding_client.redact(text)[:8192]


def events(p):
    kind = p.get("type")
    ref = p.get("call_id", "")
    if kind in ("function_call", "custom_tool_call", "local_shell_call"):
        yield "call", ref, p.get("name", kind), p.get("arguments", p.get("input", p.get("action", "")))
    elif kind in ("function_call_output", "custom_tool_call_output", "local_shell_call_output"):
        value = p.get("output", "")
        if isinstance(value, list):
            value = "\n".join(i.get("text", "") for i in value if isinstance(i, dict))
        yield "output", ref, "", value
    elif kind == "message" and p.get("role") in ("assistant", "user"):
        for c in p.get("content", []):
            if c.get("type") in ("input_image", "output_image", "input_file", "file"):
                name = c.get("filename") or c.get("file_id") or c.get("image_url") or c.get("path")
                if not isinstance(name, str) or name.startswith("data:"):
                    name = "[inline]"
                yield "attachment", "", c["type"], name.split("?")[0][:512]
            elif c.get("type") in ("input_text", "output_text"):
                for path in re.findall(r'<(?:image|file)\b[^>]*\bpath="([^"]{1,512})"', c["text"]):
                    yield "attachment", "", "path", path


def record(db, session, line, payload):
    rows = []
    for kind, ref, name, body in events(payload):
        ref = _clean(ref)
        if kind == "output" and ref:
            call = db.execute("SELECT name FROM traces WHERE session=? AND ref=? AND kind='call'",
                              (session, ref)).fetchone()
            name = call[0] if call else ""
        rows.append((session, line, kind, ref, _clean(name), _clean(body)))
    db.executemany("INSERT INTO traces VALUES(?,?,?,?,?,?)", rows)
    return len(rows)


def trace(db, session, action, query, root, scan):
    if action == "search":
        if not query or not query.strip():
            raise ValueError("Provide a trace query.")
        hits = []
        for row in db.execute("""SELECT session,line,kind,ref,name,body FROM traces
            WHERE instr(lower(name||' '||ref||' '||body),lower(?))>0 ORDER BY rowid DESC LIMIT 20""", (query,)):
            result = dict(zip(("session", "line", "kind", "ref", "name", "body"), row))
            start = max(0, result["body"].casefold().find(query.casefold()) - 80)
            result["body"] = result["body"][start:start+320]
            hits.append(result)
        return hits
    from . import project
    added = 0
    with db:
        if action in ("on", "index"):
            db.execute("BEGIN IMMEDIATE")
            added, _, partial = scan(db, project.session_file(session), session, root=root,
                                     write=True, trace=True)
            if partial:
                raise ValueError("Incomplete transcript. Retry when the writer finishes.")
        if action == "on":
            db.execute("INSERT OR IGNORE INTO tracing VALUES(?)", (session,))
        if action in ("off", "clear"):
            db.execute("DELETE FROM tracing WHERE session=?", (session,))
        if action == "clear":
            db.execute("DELETE FROM traces WHERE session=?", (session,))
            db.execute("DELETE FROM trace_sources WHERE session=?", (session,))
    enabled = db.execute("SELECT 1 FROM tracing WHERE session=?", (session,)).fetchone()
    total, = db.execute("SELECT count(*) FROM traces").fetchone()
    return dict(enabled=bool(enabled), added=added, task_events=total)


def _git(root, directory):
    repo = Path(directory).resolve(strict=True)
    if not repo.is_relative_to(root):
        raise ValueError("Repository must be inside this project.")

    def read(*args):
        proc = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false",
                               "-C", str(repo), *args], capture_output=True, timeout=15)
        if proc.returncode:
            raise ValueError("Expected a Git repository with a commit.")
        return proc.stdout

    if Path(read("rev-parse", "--show-toplevel").decode().strip()).resolve() != repo:
        raise ValueError("Pass the exact repository root with --repo.")
    head = read("rev-parse", "HEAD").decode().strip()
    branch = read("rev-parse", "--abbrev-ref", "HEAD").decode().strip()
    status = read("status", "--porcelain=v1", "--no-renames", "--untracked-files=all", "-z")
    digest = hashlib.sha256()
    files = []
    for item in status.split(b"\0"):
        if not item:
            continue
        filename = item[3:].decode("utf8", errors="replace")
        if ".codex-relay" in Path(filename).parts:
            continue
        digest.update(item + b"\0")
        files.append(filename)
        path = repo / filename
        if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(repo):
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(65536), b""):
                    digest.update(chunk)
    digest.update(read("diff", "--cached", "--raw", "--no-ext-diff", "--no-abbrev", "-z"))
    return dict(head=head, branch=branch, files=files, fingerprint=digest.hexdigest())


def checkpoint(db, root, repo):
    state = _git(root, repo)
    relative = Path(repo).resolve().relative_to(root).as_posix()
    with db:
        reviewed, = db.execute("SELECT cursor FROM review_state").fetchone()
        db.execute("INSERT OR REPLACE INTO checkpoints VALUES(?,?,?)",
                   (relative, reviewed, json.dumps(state)))
    return dict(repo=relative, reviewed=reviewed, **state)


def check_evidence(db):
    broken = []
    for item in handoff.current(db):
        try:
            proof = handoff.resolve_source(db, item)
            if item["kind"] in ("decision", "goal", "constraint") and proof["message"]["role"] != "user":
                broken.append(item["key"])
        except (ValueError, TypeError, AttributeError, KeyError):
            broken.append(item["key"])
    return broken


def doctor(db, root, coverage):
    issues, repositories = [], []
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        issues.append("database")
    stats = drafts.stats(db)
    if stats["state"] in ("invalid", "failed", "expired"):
        issues.append("draft_" + stats["state"])
    if coverage and coverage["state"] != "current":
        issues.append("capture_" + coverage["state"])
    broken = check_evidence(db)
    if broken:
        issues.append("broken_evidence")
    if db.execute("SELECT rowid FROM messages EXCEPT SELECT rowid FROM terms LIMIT 1").fetchone():
        issues.append("missing_index_entries")
    if (db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='followups'").fetchone()
            and db.execute("SELECT -id FROM followups EXCEPT SELECT rowid FROM terms LIMIT 1").fetchone()):
        issues.append("missing_followup_index_entries")
    if db.execute("SELECT count(*) FROM messages").fetchone()[0] < stats["reviewed"]:
        issues.append("invalid_cursor")
    for repo, cursor, raw in db.execute("SELECT repo,reviewed,snapshot FROM checkpoints"):
        try:
            old = json.loads(raw)
            state = _git(root, root / repo)
            changed = old != state
            repositories.append(dict(repo=repo, changed=changed, checkpoint=old["head"],
                                     head=state["head"], branch=state["branch"], reviewed=cursor))
            if changed:
                issues.append("repository_changed")
        except (OSError, ValueError, subprocess.TimeoutExpired):
            issues.append("repository_unavailable")
    return dict(ok=not issues, issues=issues, current_chat=coverage, broken_keys=broken,
                repositories=repositories, draft=stats)
