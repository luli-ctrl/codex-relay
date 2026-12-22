"""One bounded proposal at a time per task. Inference never holds a database lock."""
import json
import secrets
import time

from . import desktop, handoff, project, review

DEFAULT_CHARS = 20000
LEASE = 300  # extract() has a 240 second timeout


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS draft(
        slot INTEGER PRIMARY KEY CHECK(slot=1), ticket TEXT, state TEXT, started INTEGER,
        start_cursor INTEGER, stop_cursor INTEGER, automatic INTEGER, plan TEXT, error TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS auto_apply(
        slot INTEGER PRIMARY KEY CHECK(slot=1), session TEXT, task TEXT,
        epoch INTEGER, floor INTEGER, last_through INTEGER, applied INTEGER)""")


def policy(root, mode, minimum=None, on_change=False, *, every_turns=0, before_compact=False):
    cfg = project.settings(root)
    if not cfg:
        raise ValueError("Run relay init in this project first")
    if mode == "on" and not cfg["enabled"]:
        raise ValueError("Enable the project first")
    if minimum is not None and (minimum < 1 or mode != "on"):
        raise ValueError("Use auto on --min-chars with a positive threshold")
    if on_change and mode != "on":
        raise ValueError("Use --on-change with auto on")
    if type(every_turns) is not int or every_turns < 0 or ((every_turns or before_compact) and mode != "on"):
        raise ValueError("Use auto on with a nonnegative --every-turns or --before-compact")
    if mode != "status":
        if mode == "off":
            cfg["review_epoch"] = cfg.get("review_epoch", 0) + 1
        cfg["review_turns"] = every_turns
        cfg["review_before_compact"] = before_compact
        cfg["review_on_change"] = on_change
        cfg["auto_review"] = mode == "on"
        cfg["min_chars"] = minimum or cfg.get("min_chars", DEFAULT_CHARS)
        project.save(root/project.SETTINGS, cfg)
    return dict(enabled=bool(cfg.get("auto_review") and cfg["enabled"]),
                min_chars=cfg.get("min_chars", DEFAULT_CHARS),
                on_change=bool(cfg.get("review_on_change")),
                every_turns=cfg.get("review_turns", 0),
                before_compact=bool(cfg.get("review_before_compact")))


def apply_policy(db, root, task, session=None, mode="status", check=None):
    """Auto-apply is narrower than project-wide draft generation."""
    if mode == "off":
        with db:
            db.execute("DELETE FROM auto_apply")
    cfg = project.settings(root)
    if mode == "on":
        if not session or desktop.route(root, session) != task:
            raise ValueError("Enable from the current conversation only.")
        if not cfg.get("enabled") or not cfg.get("auto_review"):
            raise ValueError("Automatic draft generation is off. No settings changed.")
        with db:
            db.execute("BEGIN IMMEDIATE")
            if apply_policy(db, root, task, session)["enabled"]:
                raise ValueError("Auto-apply is already enabled for this chat.")
            if check(root)["state"] != "current":
                raise ValueError("Run relay sync in the current conversation first.")
            if not db.execute("SELECT 1 FROM sources WHERE session=?", (session,)).fetchone():
                raise ValueError("Sync this conversation first.")
            floor = db.execute("SELECT coalesce(max(rowid),0) FROM messages").fetchone()[0]
            db.execute("INSERT OR REPLACE INTO auto_apply VALUES(1,?,?,?,?,NULL,0)",
                       (session, task, cfg.get("review_epoch", 0), floor))
    row = db.execute("SELECT session,task,epoch,floor,last_through,applied FROM auto_apply").fetchone()
    if (not row or not cfg.get("enabled") or not cfg.get("auto_review")
            or row[2] != cfg.get("review_epoch", 0) or row[1] != task
            or (session is not None and session != row[0])):
        return dict(enabled=False)
    try:
        if desktop.route(root, row[0]) != task:
            return dict(enabled=False)
    except ValueError:
        return dict(enabled=False)
    return dict(enabled=True, after=row[3], last_through=row[4], applied_batches=row[5])


def audit(db):
    """Local triage, usable before any model request."""
    with db:
        db.execute("BEGIN")
        work = handoff.batch(db)
        if not work:
            return dict(inputs=[], trigger=False)
        data = work[1]
        return dict(through=data["through"], inputs=review.signals(data), trigger=review.urgent(data))


def stats(db):
    cursor, = db.execute("SELECT cursor FROM review_state").fetchone()
    pending, chars, turns = db.execute(
        "SELECT count(*), coalesce(sum(length(body)),0), count(CASE WHEN role='user' THEN 1 END) "
        "FROM messages WHERE rowid>?", (cursor,)
    ).fetchone()
    result = dict(reviewed=cursor, pending=pending, pending_chars=chars, pending_turns=turns, state="idle")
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


def reserve(db, automatic=False, minimum=DEFAULT_CHARS, on_change=False, *, through=None,
            every_turns=0, compact=False):
    with db:
        db.execute("BEGIN IMMEDIATE")
        info = stats(db)
        if not info["pending"] or info["state"] in ("ready", "running", "invalid"):
            return None
        if automatic and info["state"] == "failed":
            return None
        due = every_turns and info["pending_turns"] >= every_turns
        if automatic and not compact and not due and info["pending_chars"] < minimum:
            if not on_change or not review.urgent(handoff.batch(db)[1]):
                return None
        # Freeze the prefix. A concurrent ingest belongs to the following review.
        end = db.execute("SELECT max(rowid) FROM messages").fetchone()[0]
        if through is not None:
            end = min(end, through)
            if end <= info["reviewed"]:
                return None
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


def _complete(db, root, task, ticket, plan):
    """Check the original ticket, current evidence and opt-in in the write transaction."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        info = stats(db)
        if info.get("ticket") != ticket or info["state"] != "running":
            return
        if info["automatic"] and not policy(root, "status")["enabled"]:
            db.execute("UPDATE draft SET state='cancelled' WHERE ticket=?", (ticket,))
            return
        hold = "manual_draft"
        if info["automatic"]:
            hold = "auto_apply_off"
            if task and apply_policy(db, root, task)["enabled"]:
                hold = _review_hold(db, info["reviewed"], plan)
                if not hold:
                    handoff.apply_locked(db, plan)
                    db.execute("UPDATE auto_apply SET last_through=?,applied=applied+1", (plan["through"],))
                    db.execute("DELETE FROM draft WHERE ticket=?", (ticket,))
                    return
        stored = dict(plan, review_hold=hold)
        db.execute("UPDATE draft SET state='ready',plan=?,stop_cursor=? WHERE ticket=?",
                   (json.dumps(stored, ensure_ascii=False), plan["through"], ticket))


def _review_hold(db, after, plan):
    through = plan["through"]
    owner, floor = db.execute("SELECT session,floor FROM auto_apply").fetchone()
    if after < floor:
        return "before_opt_in"
    if db.execute("SELECT 1 FROM messages WHERE rowid>? LIMIT 1", (through,)).fetchone():
        return "newer_messages"
    if db.execute("SELECT 1 FROM messages WHERE rowid>? AND session<>? LIMIT 1",
                  (after, owner)).fetchone():
        return "different_chat"
    token, data = handoff.batch(db, through=through)
    if token != plan["batch"]:
        return "stale_batch"
    if handoff.locked_keys(db).intersection(op["key"] for op in plan["operations"]):
        return "locked"
    if not review.assess(data, plan["operations"])["eligible"]:
        return "needs_review"
    return None


def run(db, root, ticket, runner=handoff.extract, *, task=None):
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
            _complete(db, root, task, ticket, plan)
    except Exception as exc:
        # A provider exception can contain the transcript. Save the type only.
        finish(db, ticket, "failed", type(exc).__name__)


def launch(db, root, task, automatic=False, *, through=None, compact=False):
    minimum, on_change, every_turns = DEFAULT_CHARS, False, 0
    if automatic:
        cfg = policy(root, "status")
        if not cfg["enabled"] or (compact and not cfg["before_compact"]):
            return
        minimum, on_change, every_turns = cfg["min_chars"], cfg["on_change"], cfg["every_turns"]
    ticket = reserve(db, automatic, minimum, on_change=on_change, through=through,
                     every_turns=every_turns, compact=compact)
    if ticket:
        try:
            project.spawn_worker(root, task, "_worker", ticket)
        except OSError as exc:
            finish(db, ticket, "failed", type(exc).__name__)
            raise


def inspect(db):
    info = stats(db)
    if info["state"] not in ("ready", "invalid"):
        return info
    plan = json.loads(db.execute("SELECT plan FROM draft WHERE ticket=?", (info["ticket"],)).fetchone()[0])
    if info["state"] == "invalid":
        # Explain the first failure only on explicit inspection, never in background status.
        try:
            handoff.check(db, plan)
        except ValueError as exc:
            info["validation_error"] = str(exc)
    if info["state"] == "ready":
        missing = handoff.check(db, plan)
        info["uncited_user_inputs"] = missing
        data = handoff.batch(db, through=plan["through"])[1]
        info["review"] = review.assess(data, plan["operations"])
        info["locked"] = sorted(handoff.locked_keys(db).intersection(op["key"] for op in plan["operations"]))
        if info["locked"]:
            info["review"]["eligible"] = False
            info["review"]["reasons"].append("locked")
        info["review"]["hold"] = plan.pop("review_hold", "manual_review")
        info["uncited_preview"] = {m["id"]: m["text"][:160] for m in data["messages"]
                                   if m["id"] in missing}
    info["proposal"] = plan
    return info


def select_changes(operations, choices):
    """Review a fixed proposal. Never accept client-supplied keys, actions or sources."""
    if not isinstance(choices, list) or len(choices) != len(operations):
        raise ValueError("Review each proposed change")
    selected = []
    for op, choice in zip(operations, choices):
        if (not isinstance(choice, dict) or choice.get("key") != op["key"]
                or type(choice.get("accept")) is not bool or set(choice) - {"key","accept","value"}):
            raise ValueError("Unexpected review decision")
        if not choice["accept"]:
            continue
        if "value" in choice:
            if op["action"] == "DELETE" or not isinstance(choice["value"], str):
                raise ValueError("Cannot edit this change")
            op = dict(op, value=choice["value"].strip())
        selected.append(op)
    return selected


def resolve(db, ticket, apply, *, verify=None, choices=None):
    with db:
        db.execute("BEGIN IMMEDIATE")
        info = stats(db)
        if not ticket or ticket != info.get("ticket"):
            raise ValueError("Missing or stale ticket. Inspect the current draft first.")
        if verify is not None:
            verify(db, info)
        if apply:
            if info["state"] != "ready":
                raise ValueError("Only a validated proposal can be applied")
            plan = json.loads(db.execute("SELECT plan FROM draft WHERE ticket=?", (ticket,)).fetchone()[0])
            if choices is not None:
                handoff.check(db, plan)
                plan["operations"] = select_changes(plan["operations"], choices)
            handoff.apply_locked(db, plan)
        db.execute("DELETE FROM draft WHERE ticket=?", (ticket,))
