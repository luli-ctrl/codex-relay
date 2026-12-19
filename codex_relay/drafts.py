"""One bounded proposal at a time per task. Inference never holds a database lock."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

from . import handoff, project

DEFAULT_CHARS = 20000
LEASE = 300  # extract() has a 240 second timeout


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS draft(
        slot INTEGER PRIMARY KEY CHECK(slot=1), ticket TEXT, state TEXT, started INTEGER,
        start_cursor INTEGER, stop_cursor INTEGER, automatic INTEGER, plan TEXT, error TEXT)""")


def policy(root, mode, minimum=None):
    cfg = project.settings(root)
    if not cfg:
        raise ValueError("Run relay init in this project first")
    if mode == "on" and not cfg["enabled"]:
        raise ValueError("Enable the project first")
    if minimum is not None and (minimum < 1 or mode != "on"):
        raise ValueError("Use auto on --min-chars with a positive threshold")
    if mode != "status":
        cfg["auto_review"] = mode == "on"
        cfg["min_chars"] = minimum or cfg.get("min_chars", DEFAULT_CHARS)
        project.save(root/project.SETTINGS, cfg)
    return dict(enabled=bool(cfg.get("auto_review") and cfg["enabled"]),
                min_chars=cfg.get("min_chars", DEFAULT_CHARS))


def stats(db):
    cursor, = db.execute("SELECT cursor FROM review_state").fetchone()
    pending, chars = db.execute(
        "SELECT count(*), coalesce(sum(length(body)),0) FROM messages WHERE rowid>?", (cursor,)
    ).fetchone()
    result = dict(reviewed=cursor, pending=pending, pending_chars=chars, state="idle")
    job = db.execute("SELECT ticket,state,started,start_cursor,stop_cursor,automatic,error "
                     "FROM draft WHERE slot=1").fetchone()
    if job and job[3] == cursor:
        ticket, state, started, _, through, automatic, error = job
        if state == "running" and time.time() - started > LEASE:
            state = "expired"
        result.update(ticket=ticket, state=state, through=through, automatic=bool(automatic))
        if error:
            result["error"] = error
    return result


def reserve(db, automatic=False, minimum=DEFAULT_CHARS):
    with db:
        db.execute("BEGIN IMMEDIATE")
        info = stats(db)
        if not info["pending"] or info["state"] in ("ready", "running", "invalid"):
            return None
        if automatic and (info["pending_chars"] < minimum or info["state"] == "failed"):
            return None
        # Freeze the prefix. A concurrent ingest belongs to the following review.
        end = db.execute("SELECT max(rowid) FROM messages").fetchone()[0]
        ticket = secrets.token_hex(12)
        db.execute("INSERT OR REPLACE INTO draft VALUES(1,?,'running',?,?,?,?,NULL,NULL)",
                   (ticket, int(time.time()), info["reviewed"], end, int(automatic)))
        return ticket


def finish(db, ticket, state, error=None, plan=None):
    with db:
        db.execute("""UPDATE draft SET state=?,error=?,plan=?,stop_cursor=coalesce(?,stop_cursor)
                   WHERE slot=1 AND ticket=? AND state='running'
                   AND start_cursor=(SELECT cursor FROM review_state)""",
                   (state, error, json.dumps(plan, ensure_ascii=False) if plan else None,
                    plan["through"] if plan else None, ticket))


def run(db, root, ticket, runner=handoff.extract):
    try:
        with db:
            db.execute("BEGIN")
            info = stats(db)
            if info.get("ticket") != ticket or info["state"] != "running":
                return
            if info["automatic"] and not policy(root, "status")["enabled"]:
                finish(db, ticket, "cancelled")
                return
            token, data = handoff.batch(db, through=info["through"])
        ops = runner(data)
        plan = dict(batch=token, through=data["through"], operations=ops)
        try:
            handoff.validate(data, ops)
        except (ValueError, TypeError, KeyError):
            finish(db, ticket, "invalid", "Evidence check failed. Inspect or discard.", plan)
        else:
            finish(db, ticket, "ready", plan=plan)
    except Exception as exc:
        # A provider exception can contain the transcript. Save the type only.
        finish(db, ticket, "failed", type(exc).__name__)


def launch(db, root, task, automatic=False):
    minimum = DEFAULT_CHARS
    if automatic:
        cfg = policy(root, "status")
        if not cfg["enabled"]:
            return
        minimum = cfg["min_chars"]
    ticket = reserve(db, automatic, minimum)
    if ticket:
        script = Path(sys.argv[0]).absolute()
        command = [str(script), "--project", str(root), "--task", task, "_worker", ticket]
        if script.suffix == ".py":
            command.insert(0, sys.executable)
        try:
            env = dict(os.environ, RELAY_WORKER="1")
            env.pop("CODEX_THREAD_ID", None)
            subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True, cwd=root, env=env)
        except OSError as exc:
            finish(db, ticket, "failed", type(exc).__name__)
            raise


def inspect(db):
    info = stats(db)
    if info["state"] not in ("ready", "invalid"):
        return info
    plan = json.loads(db.execute("SELECT plan FROM draft WHERE ticket=?", (info["ticket"],)).fetchone()[0])
    if info["state"] == "ready":
        missing = handoff.check(db, plan)
        info["uncited_user_inputs"] = missing
        data = handoff.batch(db, through=plan["through"])[1]
        info["uncited_preview"] = {m["id"]: m["text"][:160] for m in data["messages"]
                                   if m["id"] in missing}
    info["proposal"] = plan
    return info


def resolve(db, ticket, apply):
    with db:
        db.execute("BEGIN IMMEDIATE")
        info = stats(db)
        if not ticket or ticket != info.get("ticket"):
            raise ValueError("Missing or stale ticket. Inspect the current draft first.")
        if apply:
            if info["state"] != "ready":
                raise ValueError("Only a validated proposal can be applied")
            plan = json.loads(db.execute("SELECT plan FROM draft WHERE ticket=?", (ticket,)).fetchone()[0])
            handoff.apply_locked(db, plan)
        db.execute("DELETE FROM draft WHERE ticket=?", (ticket,))
