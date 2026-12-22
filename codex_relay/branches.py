"""Independent topic tasks with scoped evidence and previewed three-way merges."""
from contextlib import closing
import hashlib
import json
import secrets
import sqlite3
import time

from . import desktop, drafts, handoff, project, storage, transfer


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS branch_origin(
            slot INTEGER PRIMARY KEY CHECK(slot=1), parent TEXT, identity TEXT, baseline TEXT);
        CREATE TABLE IF NOT EXISTS merge_base(
            child TEXT, key TEXT, item TEXT, PRIMARY KEY(child,key));
    """)


def _identity(db):
    return db.execute("SELECT task FROM review_state").fetchone()[0]


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _index(db):
    return {m["key"]: m for m in handoff.current(db)}


def _content(item):
    return [item["kind"], item["value"]] if item else None


def suggest(db, query):
    """Local character-pair overlap, with goals and constraints called out separately."""
    def pairs(text):
        return {word[i:i+2] for word in text.casefold().split() for i in range(max(1, len(word)-1))}
    words = pairs(query)
    if not words:
        raise ValueError("Provide a topic")
    matches, rules = [], []
    for item in handoff.current(db):
        text = " ".join((item["key"], item["value"], item["quote"]))
        score = len(words & pairs(text))
        if score:
            matches.append((score, item["key"]))
        if item["kind"] in ("goal", "constraint"):
            rules.append(item["key"])
    return dict(matches=[key for _, key in sorted(matches, reverse=True)[:12]], rules=rules)


def _selected(db, keys):
    items = _index(db)
    if not keys or set(keys) - items.keys():
        raise ValueError("Select existing keys from relay list.")
    return {key: items[key] for key in sorted(set(keys))}


def start(db, root, task, keys, topic=None):
    if not project.settings(root).get("enabled"):
        raise ValueError("Enable this project first.")
    if topic is not None and (not topic.strip() or len(topic) > 200 or len(topic.splitlines()) != 1
                              or any(c in topic for c in "<>\r\n")):
        raise ValueError("Use a single topic line up to 200 characters without angle brackets.")
    with db:
        db.execute("BEGIN")
        base = _selected(db, keys)
        pending = drafts.stats(db)["pending"]
        identity = _identity(db)
    code = secrets.token_hex(16)
    expires = int(time.time()) + transfer.LIFETIME
    prompt = (f"用 $codex-relay 开始独立旁支，先运行 relay branch join {code}。"
              "成功后只根据选中的记忆讨论，不要接管或修改主线。失败时停止并说明原因。")
    if topic:
        prompt += f"讨论主题为「{topic.strip()}」。"
    with closing(sqlite3.connect(desktop.registry(root))) as registry, registry:
        desktop.setup_registry(registry)
        registry.execute("DELETE FROM topics WHERE expires<=?", (time.time(),))
        registry.execute("INSERT INTO topics VALUES(?,?,?,?,?)",
                         (code, task, identity, json.dumps(base), expires))
        owner = registry.execute("SELECT session FROM bindings WHERE task=? AND active=1",
                                 (task,)).fetchone()
        registry.execute("INSERT INTO topic_openers VALUES(?,?,?)",
                         (code, owner[0] if owner else task, prompt))
    return dict(code=code, expires=expires, keys=list(base), pending=pending, prompt=prompt)


def _copy(target, source, item):
    """Carry only the cited quote across tasks, leaving unrelated context behind."""
    proof = handoff.evidence(source, item["key"])
    role = proof["message"]["role"]
    if item["quote"] not in proof["message"]["text"]:
        raise ValueError("Broken source citation.")
    if item["kind"] in ("decision", "goal", "constraint") and role != "user":
        raise ValueError("Binding memory needs user evidence.")
    ref = "ref." + _digest([proof["session"], proof["line"], role, item["quote"]])
    target.execute("INSERT OR IGNORE INTO linked_quotes VALUES(?,?,?,?,?)",
                   (ref, proof["session"], proof["line"], role, item["quote"]))
    target.execute("INSERT OR REPLACE INTO memory VALUES(:key,:kind,:value,:source,:quote)",
                   dict(item, source=ref))


def join(root, code, connect, scan, ingest):
    child = storage.choose_task()
    if not desktop.registry(root).is_file() or not project.settings(root).get("enabled"):
        raise ValueError("No active topic here.")
    with closing(sqlite3.connect(desktop.registry(root))) as registry, registry:
        desktop.setup_registry(registry)
        registry.execute("BEGIN IMMEDIATE")
        offer = registry.execute("SELECT parent,identity,baseline FROM topics WHERE code=? AND expires>?",
                                 (code, time.time())).fetchone()
        if not offer:
            raise ValueError("Unknown, expired or consumed topic.")
        parent, identity, baseline = offer
        if parent == child or desktop.check_destination(root, registry, child, parent, connect):
            raise ValueError("Use a fresh independent chat.")
        path = project.session_file(child)
        opener = registry.execute("SELECT owner,prompt FROM topic_openers WHERE code=?", (code,)).fetchone()
        transfer.verify_opener(root, child, path, "branch join", code, scan, desktop_request=opener)
        src = storage.database_path(root, parent)
        with closing(sqlite3.connect(src.as_uri()+"?mode=ro", uri=True)) as source:
            source.execute("BEGIN")
            base = json.loads(baseline)
            if _identity(source) != identity or _selected(source, base) != base:
                raise ValueError("Selected parent memory changed. Prepare a new topic.")
            dest = storage.database_path(root, child, create=True)
            with closing(connect(dest)) as db, db:
                ingest(db, path, child, root=root, require_complete=True)
                db.execute("BEGIN IMMEDIATE")
                if (_index(db) or db.execute("SELECT 1 FROM branch_origin").fetchone()
                        or drafts.stats(db)["state"] != "idle"
                        or db.execute("SELECT 1 FROM messages WHERE session<>?", (child,)).fetchone()):
                    raise ValueError("Destination already in use.")
                for item in base.values():
                    _copy(db, source, item)
                db.execute("INSERT INTO branch_origin VALUES(1,?,?,?)", offer)
                registry.execute("DELETE FROM topics WHERE code=?", (code,))
                registry.execute("INSERT INTO children VALUES(?,?)", (child, parent))
                return dict(state="joined", parent=parent, task=child, memory=handoff.current(db))


def info(db, root, task):
    row = db.execute("SELECT parent,baseline FROM branch_origin").fetchone()
    children = []
    if desktop.registry(root).exists():
        with closing(sqlite3.connect(desktop.registry(root))) as registry:
            desktop.setup_registry(registry)
            children = [r[0] for r in registry.execute("SELECT child FROM children WHERE parent=?", (task,))]
    return dict(task=task, parent=row[0] if row else None,
                inherited=sorted(json.loads(row[1])) if row else [], children=children)


def lookup(db, root, key):
    """Resolve one frozen citation, even if the parent has since changed its mind."""
    row = db.execute("SELECT parent,identity,baseline FROM branch_origin").fetchone()
    if not row or key not in json.loads(row[2]):
        raise ValueError("Only inherited keys have parent evidence.")
    item = json.loads(row[2])[key]
    path = storage.database_path(root, row[0])
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as parent:
        if _identity(parent) != row[1]:
            raise ValueError("Parent task has been replaced.")
        return handoff.resolve_source(parent, item)


def merge(db, root, task, child, keys=None, apply=None, prefer_branch=False, *, scan=None):
    """Preview only unless an exact revision and specific keys were approved."""
    if child == task or (apply and not keys):
        raise ValueError("Apply requires a child task and explicit --only keys.")
    path = storage.database_path(root, child)
    if not path.is_file():
        raise ValueError("Unknown child task.")
    with closing(sqlite3.connect(path.as_uri()+"?mode=rw", uri=True)) as source, db:
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        source.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        row = source.execute("SELECT parent,identity,baseline FROM branch_origin").fetchone()
        if not row or row[:2] != (task, _identity(db)):
            raise ValueError("Expected a direct child of this task.")
        baseline = json.loads(row[2])
        parent = _index(db)
        items = _selected(source, keys) if keys else _index(source)
        original = {k: json.loads(v) for k, v in db.execute(
            "SELECT key,item FROM merge_base WHERE child=?", (_identity(source),))}
        changes, conflicts = [], []
        for key, item in items.items():
            old = original.get(key, baseline.get(key))
            before = parent.get(key)
            if _content(item) in (_content(old), _content(before)):
                continue
            if before != old:
                conflicts.append(key)
            changes.append(dict(key=key, base=old, current=before, proposed=item))
        status = [drafts.stats(conn) for conn in (db, source)]
        locked = sorted(handoff.locked_keys(db).intersection(c["key"] for c in changes))
        digest = _digest([_identity(db), _identity(source), changes, status, sorted(items), locked])
        if apply:
            if apply != digest:
                raise ValueError("Stale merge preview. Inspect the selected keys again.")
            handoff.require_unlocked(db, (c["key"] for c in changes))
            if conflicts and not prefer_branch:
                raise ValueError("Conflicting changes. Resolve explicitly or narrow the keys.")
            if not changes or any(s["state"] in ("running", "ready", "invalid") for s in status):
                raise ValueError("No changes or unresolved drafts. Review before merging.")
            if scan is not None:
                verify_live(root, task, db, scan)
                verify_live(root, child, source, scan)
            if status[1]["pending"]:
                raise ValueError("Finish reviewing the branch first.")
            for change in changes:
                current = change["current"]
                if current and current["kind"] in ("goal", "constraint", "decision"):
                    proof = handoff.evidence(source, change["key"])
                    if proof["message"]["role"] != "user":
                        raise ValueError("A report cannot replace a user decision.")
                _copy(db, source, change["proposed"])
            merged = _index(db)
            for change in changes:
                key = change["key"]
                db.execute("INSERT OR REPLACE INTO merge_base VALUES(?,?,?)",
                           (_identity(source), key, json.dumps(merged[key])))
        return dict(changes=changes, conflicts=conflicts, locked=locked, revision=digest, applied=bool(apply),
                    parent_pending=status[0]["pending"], branch_pending=status[1]["pending"])


def verify_live(root, task, db, scan):
    """Reject a merge if an active chat has a new unindexed user correction."""
    with closing(sqlite3.connect(desktop.registry(root))) as registry:
        row = registry.execute("SELECT session FROM bindings WHERE task=? AND active=1",
                               (task,)).fetchone()
    session = row[0] if row else task
    _, users, partial = scan(db, project.session_file(session), session, root=root)
    if users or partial:
        raise ValueError("Sync both conversations and review new user input before merging.")
