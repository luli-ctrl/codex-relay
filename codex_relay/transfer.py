"""Project-local handoff coordination. The desktop Skill opens the new chat."""
from contextlib import closing
import json
import secrets
import sqlite3
import time

from . import desktop, drafts, handoff, project, storage

LIFETIME = 30 * 60


def _owner(bindings, task, session):
    row = bindings.execute("SELECT session FROM bindings WHERE task=? AND active=1",
                           (task,)).fetchone()
    if (row[0] if row else task) != session:
        raise ValueError("This conversation no longer owns the task.")


def status(root):
    """The source can check success even when its task is now bound elsewhere."""
    session = storage.choose_task()
    path = desktop.registry(root)
    if not path.is_file():
        return dict(state="idle")
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as bindings:
        bindings.execute("BEGIN")
        binding = bindings.execute("SELECT task,active FROM bindings WHERE session=?", (session,)).fetchone()
        if binding and not binding[1]:
            return dict(state="handed_off", task=binding[0])
        if bindings.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='transfers'").fetchone():
            row = bindings.execute("SELECT task,cutoff,expires,code IS NOT NULL FROM transfers "
                                   "WHERE owner=?", (session,)).fetchone()
            if row:
                state = "issued" if row[3] else "pending"
                return dict(state="expired" if row[2] <= time.time() else state,
                            task=row[0], cutoff=row[1], expires=row[2])
    return dict(state="active" if binding else "idle")


def cancel(root):
    session = storage.choose_task()
    task = desktop.route(root, session)
    if not desktop.registry(root).exists():
        return dict(state="cancelled", revoked=False)
    with closing(sqlite3.connect(desktop.registry(root))) as bindings, bindings:
        desktop.setup_registry(bindings)
        revoked = bindings.execute("DELETE FROM transfers WHERE task=? AND owner=?",
                                   (task, session)).rowcount
    return dict(state="cancelled", revoked=bool(revoked))


def _boundary(db, bindings, task, session, now):
    """Freeze once. Only late user input or another chat can extend the review boundary."""
    row = bindings.execute("SELECT cutoff,code,reviewed,filename,expires FROM transfers "
                           "WHERE task=? AND owner=? AND expires>?", (task, session, now)).fetchone()
    if row and not db.execute("SELECT 1 FROM messages WHERE rowid>? "
                              "AND (role='user' OR session<>?) LIMIT 1", (row[0], session)).fetchone():
        return row
    cutoff, = db.execute("SELECT coalesce(max(rowid),0) FROM messages").fetchone()
    if not cutoff:
        raise ValueError("No conversation messages available for transfer.")
    bindings.execute("INSERT OR REPLACE INTO transfers(task,owner,cutoff,expires) VALUES(?,?,?,?)",
                     (task, session, cutoff, now + LIFETIME))
    return cutoff, None, None, None, now + LIFETIME


def opening_prompt(code):
    return (f"用 $codex-relay 接管当前工程的任务。先运行 relay accept {code}。"
            "成功后读取交接摘要，核对工程文件、待审阅消息和用户授权，再继续未完成的工作。"
            "如果接管失败，请停止并报告原因，不要自行切换任务。")


def prepare(db, root, task, session, *, start_review=False):
    """Called after strict local sync. Never apply or discard a proposal here."""
    now = int(time.time())
    with closing(sqlite3.connect(desktop.registry(root))) as bindings, bindings:
        desktop.setup_registry(bindings)
        bindings.execute("BEGIN IMMEDIATE")
        _owner(bindings, task, session)
        cutoff, code, reviewed, filename, expires = _boundary(db, bindings, task, session, now)
        info = drafts.stats(db)
        if info["reviewed"] >= cutoff:
            report = handoff.render_with_status(db, allow_pending=True)
            if report["pending_user_messages"]:
                raise ValueError("User input arrived during preparation. Run relay transfer again.")
            path = desktop.save_snapshot(storage.database_path(root, task).parent, report["handoff"])
            if not code or reviewed != report["reviewed"] or filename != path.name:
                code, expires = secrets.token_hex(16), now + LIFETIME
                bindings.execute("UPDATE transfers SET code=?,reviewed=?,filename=?,expires=? "
                                 "WHERE task=?", (code, report["reviewed"], path.name, expires, task))
            prompt = opening_prompt(code)
            return dict(state="ready", cutoff=cutoff, reviewed=report["reviewed"],
                        pending_assistant=report["pending_after_snapshot"], snapshot=str(path),
                        code=code, expires=expires, prompt=prompt)
    if start_review and info["state"] in ("idle", "failed", "expired", "cancelled"):
        drafts.launch(db, root, task, through=cutoff)
        info = drafts.stats(db)
    action = {"running": "wait", "ready": "inspect", "invalid": "repair",
              "failed": "retry", "expired": "retry"}.get(info["state"], "review")
    users, = db.execute("SELECT count(*) FROM messages WHERE rowid>? AND rowid<=? AND role='user'",
                        (info["reviewed"], cutoff)).fetchone()
    return dict(state="pending", action=action, cutoff=cutoff, pending_users=users, draft=info)


def accept(root, code, connect, scan, ingest):
    """Recheck both live transcripts before consuming the single-use code."""
    session = storage.choose_task()
    registry = desktop.registry(root)
    if not registry.is_file() or not project.settings(root).get("enabled"):
        raise ValueError("No enabled transfer in this project.")
    with closing(sqlite3.connect(registry)) as bindings, bindings:
        desktop.setup_registry(bindings)
        bindings.execute("BEGIN IMMEDIATE")
        row = bindings.execute("SELECT task,owner,reviewed,filename,expires FROM transfers "
                               "WHERE code=?", (code,)).fetchone()
        if not row or row[4] <= time.time():
            raise ValueError("Unknown, expired or consumed transfer. Prepare a new one in the source chat.")
        task, owner, reviewed, filename, _ = row
        _owner(bindings, task, owner)
        if session in (task, owner) or desktop.check_destination(root, bindings, session, task, connect):
            raise ValueError("Use a fresh chat to accept this transfer.")
        verify_opener(root, session, project.session_file(session), "accept", code, scan,
                      desktop_request=(owner, opening_prompt(code)))
        database = storage.database_path(root, task)
        if not database.is_file():
            raise ValueError("Source task unavailable.")
        source = project.session_file(owner)
        with closing(connect(database)) as db:
            ingest(db, source, owner, root=root, require_complete=True)
            # Hold the task against writes until binding and ticket consumption commit.
            db.execute("BEGIN IMMEDIATE")
            path = database.parent / filename
            if path.parent != database.parent:
                raise ValueError("Invalid transfer snapshot.")
            report = desktop.preview(root, path)
            foreign = db.execute("SELECT 1 FROM messages WHERE rowid>? AND session<>? LIMIT 1",
                                 (reviewed, owner)).fetchone()
            if foreign or report["pending_user_messages"] or report["reviewed"] != reviewed:
                raise ValueError("Source changed. Review new messages and prepare a new transfer.")
            if time.time() >= row[4] or not project.settings(root).get("enabled"):
                raise ValueError("Transfer expired or project disabled.")
            desktop.bind(bindings, task, session)
            bindings.commit()
    return dict(state="accepted", **report)


def _desktop_opener(path, owner, prompt):
    """Match the one exact desktop envelope issued by this task, never arbitrary tool text."""
    expected = (f"<codex_delegation>\n  <source_thread_id>{owner}</source_thread_id>\n"
                f"  <input>{prompt}</input>\n</codex_delegation>")
    turns = 0
    opened = False
    with path.open("rb") as stream:
        for raw in stream:
            event = json.loads(raw)
            item = event["payload"]
            if event["type"] == "event_msg" and item.get("type") == "task_started":
                turns += 1
            if event["type"] != "response_item":
                continue
            kind = item.get("type")
            delegated = (kind == "function_call_output" and item.get("namespace") == "codex_app"
                         and not item.get("call_id"))
            if opened:
                # The desktop may retry the same request after a failed first attempt.
                if delegated and (item.get("name") != "send_message_to_thread"
                                  or item.get("output") != expected):
                    return False
                continue
            if kind == "additional_tools" or (kind == "message" and item.get("role") == "developer"):
                continue
            if kind == "message" and item.get("role") == "user":
                text = "".join(c.get("text", "") for c in item.get("content", []))
                if text.lstrip().startswith(("<environment_context>", "# AGENTS.md instructions for ")):
                    continue
            opened = (turns == 1 and delegated and item.get("name") == "create_thread"
                      and item.get("output") == expected)
            if not opened:
                return False
    return opened


def verify_opener(root, session, path, command, code, scan, *, desktop_request=None):
    matches = []
    _, users, partial = scan(None, path, session, root=root,
                             on_user=lambda text: matches.append(f"relay {command} {code}" in text))
    if not partial and not users and desktop_request and _desktop_opener(path, *desktop_request):
        return
    if partial or users != 1 or matches != [True]:
        raise ValueError("Use a fresh chat with the supplied opening prompt as its only request.")
