"""Experimental local index. Use one database per task."""
import argparse
from contextlib import closing, nullcontext
import hashlib
import heapq
import json
import os
import subprocess
import sys
from . import (__version__, autoembed, branches, desktop, diagnostics, drafts, embedding, handoff,
               portable, project, semantic, embedding_client, storage, transfer)
import sqlite3
import unicodedata
from pathlib import Path


def normalize(s):
    return unicodedata.normalize("NFKC", s).casefold()


def grams(s):
    s = normalize(s)
    # Encode pairs as ASCII tokens so punctuation and code identifiers survive.
    return [f"g{ord(a):x}z{ord(b):x}" for a, b in zip(s, s[1:])]


def _user_parts(row, role, body):
    if role != "user" or not body.lstrip().startswith(
            ("# Response annotations:", "<send_user_message_question_reply>")):
        return None
    try:
        parts = list(handoff.split_message(row, role, body))
        if any(not isinstance(p.get(k, ""), str) for p in parts for k in ("text", "selection")):
            return []
        return parts
    except (ValueError, TypeError, KeyError, AttributeError):
        # Retain the raw record for review without attributing malformed quotes to the user.
        return []


def connect(path):
    db = sqlite3.connect(path, timeout=10)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS sources(
            session TEXT PRIMARY KEY, pos INTEGER, line INTEGER, digest TEXT);
        CREATE TABLE IF NOT EXISTS messages(
            session TEXT, line INTEGER, role TEXT, body TEXT, UNIQUE(session,line));
        CREATE TABLE IF NOT EXISTS followups(
            id INTEGER PRIMARY KEY, session TEXT, line INTEGER, role TEXT, body TEXT,
            anchor INTEGER NOT NULL, included_as INTEGER, UNIQUE(session,line));
        CREATE VIRTUAL TABLE IF NOT EXISTS terms USING fts5(pairs, content='', detail=none);
    """)
    handoff.setup(db)
    drafts.setup(db)
    autoembed.setup(db)
    branches.setup(db)
    diagnostics.setup(db)
    return db


def index_message(db, row, role, body):
    parts = _user_parts(row, role, body)
    if parts:
        # Index decoded JSON text, including Unicode escaped by the client.
        body = "\n".join(p.get(k, "") for p in parts for k in ("text", "selection"))
    db.execute("INSERT INTO terms(rowid,pairs) VALUES(?,?)",
               (row, " ".join(set(grams(body)))))


def _scan(db, path, expected_session=None, *, root=None, write=False, on_user=None, trace=False, followup=False):
    """Share prefix checks and filtering between read-only gap checks and ingestion."""
    with open(path, "rb") as src:
        first = json.loads(src.readline())
        if first["type"] != "session_meta":
            raise ValueError("Expected Codex session_meta")
        session = first["payload"]["id"]
        if expected_session is not None and expected_session != session:
            raise ValueError("Unexpected transcript session")
        if root is not None and not project.belongs_to(root, first["payload"]):
            raise ValueError("Current transcript is from a different project")
        table = "trace_sources" if trace else "sources"
        state = None
        if db is not None:
            state = db.execute(f"SELECT pos,line,digest FROM {table} WHERE session=?", (session,)).fetchone()
        src.seek(0)
        pos, line = 0, 0
        digest = hashlib.sha256()
        if state:
            pos, line, expected = state
            remaining = pos
            while remaining:
                block = src.read(min(remaining, 65536))
                if not block:
                    raise ValueError("Transcript truncated. Rebuild into a fresh database.")
                remaining -= len(block)
                digest.update(block)
            if digest.hexdigest() != expected:
                raise ValueError("Transcript changed. Rebuild into a fresh database.")
        if followup and write:
            anchor = db.execute("SELECT coalesce(max(rowid),0) FROM messages").fetchone()[0]
        added = users = 0
        incomplete = False
        for raw in src:
            if not raw.endswith(b"\n"):
                incomplete = True
                break  # Writer may still be appending this record.
            digest.update(raw)
            line += 1
            pos += len(raw)
            event = json.loads(raw)
            if event["type"] != "response_item":
                continue
            p = event["payload"]
            if trace:
                added += diagnostics.record(db, session, line, p)
                continue
            role = p.get("role")
            if p.get("type") != "message" or role not in ("user", "assistant"):
                continue
            body = "\n".join(c["text"] for c in p["content"]
                             if c["type"] in ("input_text", "output_text"))
            if not body or (role == "user" and body.lstrip().startswith(
                    ("<environment_context>", "# AGENTS.md instructions for "))):
                continue
            added += 1
            users += role == "user"
            if role == "user" and on_user is not None:
                on_user(body)
            if not write:
                continue
            body = embedding_client.redact(body)
            if followup:
                # Negative FTS IDs keep supplements searchable without advancing review.
                row = -db.execute("INSERT INTO followups(session,line,role,body,anchor) VALUES(?,?,?,?,?)",
                                  (session, line, role, body, anchor)).lastrowid
            else:
                row = db.execute("INSERT INTO messages VALUES(?,?,?,?)",
                                 (session, line, role, body)).lastrowid
            index_message(db, row, role, body)
        if write:
            db.execute(f"INSERT OR REPLACE INTO {table} VALUES(?,?,?,?)",
                       (session, pos, line, digest.hexdigest()))
        return added, users, incomplete


def ingest(db, path, expected_session=None, *, root=None, require_complete=False, binding=None):
    with db:
        db.execute("BEGIN IMMEDIATE")
        if binding and desktop.binding(root, expected_session) != binding:
            raise ValueError("Conversation ownership changed during capture. Retry.")
        followup = binding is not None and not binding[1]
        added, _, incomplete = _scan(db, path, expected_session, root=root, write=True, followup=followup)
    if not followup and expected_session and root and db.execute(
            "SELECT 1 FROM tracing WHERE session=?", (expected_session,)).fetchone():
        with db:
            db.execute("BEGIN IMMEDIATE")
            _scan(db, path, expected_session, root=root, write=True, trace=True)
    if require_complete and incomplete:
        raise ValueError("Transcript ends with an incomplete line. Retry after it finishes writing.")
    return added


def coverage(root, session=None):
    """Compare just this conversation to its routed index, without copying or indexing text."""
    if not session and not os.getenv("CODEX_THREAD_ID"):
        return dict(state="no_current_chat")
    try:
        session = storage.choose_task(session)
        task, active = desktop.binding(root, session)
        path = project.session_file(session)
        database = storage.database_path(root, task)
        reader = (closing(sqlite3.connect(database.as_uri()+"?mode=ro", uri=True))
                  if database.is_file() else nullcontext(None))
        with reader as db:
            pending = 0
            if db is not None:
                db.execute("BEGIN")
                pending = db.execute(
                    "SELECT count(*) FROM messages WHERE rowid>(SELECT cursor FROM review_state)"
                ).fetchone()[0]
            missing, users, partial = _scan(db, path, session, root=root)
        return dict(state="incomplete" if partial else "behind" if missing else "current",
                    missing=missing, missing_user_messages=users, pending_review=pending,
                    partial_line=partial, **({} if active else {"mode": "followup"}))
    except (KeyError, TypeError, ValueError, AttributeError, OSError, sqlite3.Error) as error:
        # Never include raw transcript data in status output.
        return dict(state="unavailable", reason=type(error).__name__)


def gaps(root, task, *, repair=False):
    """Check only linked chats. Never trigger trace collection, model jobs or uploads."""
    path = storage.database_path(root, task)
    if not path.is_file():
        raise ValueError("Task database not found")
    linked = {}
    registry = desktop.registry(root)
    if registry.is_file():
        with closing(sqlite3.connect(registry.as_uri()+"?mode=ro", uri=True)) as bindings:
            linked = {sid: bool(active) for sid, active in bindings.execute(
                "SELECT session,active FROM bindings WHERE task=? ORDER BY active DESC,session", (task,))}
    if not linked:
        if desktop.binding(root, task) != (task, True):
            raise ValueError("This chat is linked to a different task.")
        linked[task] = True
    results = []
    connection = connect(path) if repair else sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)
    with closing(connection) as db:
        for sid, active in linked.items():
            result = dict(session=sid, mode="main" if active else "followup")
            try:
                file = project.session_file(storage.task_name(sid))
                with db:
                    db.execute("BEGIN IMMEDIATE" if repair else "BEGIN")
                    if desktop.binding(root, sid) != (task, active):
                        raise ValueError("Conversation binding changed")
                    count, users, partial = _scan(db, file, sid, root=root, write=repair, followup=not active)
                state = "incomplete" if partial else "behind" if count and not repair else "current"
                result.update(state=state, missing=0 if repair else count,
                              missing_user_messages=0 if repair else users, partial_line=partial,
                              added=count if repair else 0, added_users=users if repair else 0)
            except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error) as error:
                result.update(state="unavailable", reason=type(error).__name__)
            results.append(result)
    return dict(task=task, ok=all(r["state"] == "current" for r in results), chats=results)


def include_followups(db, root, task, ids):
    """Queue explicitly chosen source messages. Do not apply proposed memory."""
    session = storage.choose_task()
    with db:
        db.execute("BEGIN IMMEDIATE")
        if desktop.route(root, session) != task:
            raise ValueError("Use the active conversation to include follow-ups.")
        for number in sorted(ids):
            if not 0 < number < 2**63:
                raise ValueError("Invalid follow-up ID")
            item = db.execute("SELECT session,line,role,body FROM followups "
                              "WHERE id=? AND included_as IS NULL", (number,)).fetchone()
            if not item or desktop.binding(root, item[0]) != (task, False):
                raise ValueError("Unknown or already included follow-up. Check the task and IDs.")
            row = db.execute("INSERT INTO messages VALUES(?,?,?,?)", item).lastrowid
            index_message(db, row, item[2], item[3])
            db.execute("UPDATE followups SET included_as=? WHERE id=?", (row, number))
    return dict(queued=len(ids), pending=drafts.stats(db)["pending"])


def _excerpt(text, words):
    offset = next((text.index(w) for w in words if w in text), 0)
    start = max(0, offset - 65)
    return text[start:start+190]


def _matches(row, role, body, words):
    parts = _user_parts(row, role, body)
    if parts is None:
        text = normalize(body)
        if all(w in text for w in words):
            yield dict(excerpt=_excerpt(text, words))
        return
    if not parts:
        if all(w in normalize(body) for w in words):
            yield dict(excerpt="", matched_in="unparsed")
        return
    for part in parts:
        text = normalize(part["text"])
        selection = normalize(part.get("selection", ""))
        if not all(w in text or w in selection for w in words):
            continue
        where = "text" if all(w in text for w in words) else (
            "selection" if all(w in selection for w in words) else "both")
        yield dict(source=part["id"], matched_in=where, excerpt=_excerpt(text, words),
                   selection_excerpt=_excerpt(selection, words))


def message_rows(db, words, role=None, *, session=None, before=None, after=0, ranked=False,
                 scope="all"):
    """Merge two streams by insertion order without changing existing message IDs."""
    tokens = sorted({g for w in words for g in grams(w)})
    extra = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='followups'").fetchone()
    boundary = None
    if before is not None and before < 0:
        boundary = db.execute("SELECT anchor FROM followups WHERE id=?", (-before,)).fetchone()
        if not boundary:
            raise ValueError("Unknown history cursor")

    def stream(followup):
        ref = "-m.id" if followup else "m.rowid"
        anchor = "m.anchor" if followup else "m.rowid"
        seq = "m.id" if followup else "0"
        table = "followups" if followup else "messages"
        score = "t.rank" if ranked and tokens else "0"
        sql = f"SELECT {ref},session,line,role,body,{score},{anchor},{seq} FROM {table} m"
        args, filters = [], []
        if followup:
            filters.append("m.included_as IS NULL")
        if tokens:
            sql += " JOIN terms t ON " + ("m.id=-t.rowid" if followup else "m.rowid=t.rowid")
            filters.append("terms MATCH ?")
            args.append(" AND ".join(tokens))
        for column, value in (("role", role), ("session", session)):
            if value:
                filters.append(column+"=?")
                args.append(value)
        if before is not None:
            if boundary and followup:
                filters.append("m.id<?")
                args.append(-before)
            elif boundary:
                filters.append("m.rowid<=?")
                args.append(boundary[0])
            else:
                filters.append(anchor+"<?")
                args.append(before)
        if after:
            filters.append("m.rowid>?")
            args.append(after)
        if filters:
            sql += " WHERE " + " AND ".join(filters)
        sql += " ORDER BY " + ("t.rank, " if ranked and tokens else "") + "m.rowid DESC"
        return db.execute(sql, args)

    streams = []
    if scope != "followup":
        streams.append(stream(False))
    if extra and scope != "main" and not after:
        streams.append(stream(True))
    for row in heapq.merge(*streams, key=lambda r: (r[5], -r[6], -r[7])):
        yield row[:5]


def search(db, query, role=None, limit=10):
    words = normalize(query).split()
    if not words:
        raise ValueError("Empty query")
    for row, session, line, source, body in message_rows(db, words, role, ranked=True):
        for match in _matches(row, source, body, words):
            if row < 0:
                match.update(followup=True, followup_id=-row)
            yield dict(session=session, line=line, role=source, **match)
            limit -= 1
            if limit <= 0:
                return


def lookup(db, query, role=None, *, hybrid=False, model=embedding_client.DEFAULT_MODEL, limit=10):
    auto = role == "auto" or (role is None and hybrid)
    prefer = semantic.preferred_role(normalize(query)) if auto else None
    scope = role if role in ("user", "assistant") else None
    speakers = ("user", "assistant") if prefer else (scope,)
    lexical = [hit for speaker in speakers
               for hit in search(db, query, speaker, limit=3*limit if hybrid else limit)]
    if hybrid:
        hits, warning = semantic.hybrid(db, query, lexical, scope, model, limit, prefer=prefer)
    else:
        hits, warning = semantic.prioritize(lexical, prefer, limit), None
    if prefer:
        for hit in hits:
            hit["preferred_role"] = prefer
    return hits, warning


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--project", type=Path, help="Codex workspace (default: working directory)")
    parser.add_argument("--task", help="Explicitly select an existing task or name a new one")
    parser.add_argument("--database", type=Path, help="Legacy custom database path")
    sub = parser.add_subparsers(dest="command", required=True)
    viewer = sub.add_parser("ui", help="Open the project memory browser on localhost")
    viewer.add_argument("--stop", action="store_true", help="Stop this project's memory browser")
    viewer.add_argument("--no-open", action="store_true", help="Only print the private browser link")
    viewer.add_argument("--port", type=int, default=0, help="Local port (default: auto)")
    management = {"init": "Enable project-local capture", "enable": "Restore local hooks",
                  "disable": "Stop local capture without removing history",
                  "status": "Show hook configuration and last local capture"}
    for name, help_text in management.items():
        command_parser = sub.add_parser(name, help=help_text)
        if name == "status":
            command_parser.add_argument("--check", action="store_true",
                                        help="Inspect live hook discovery and trust using Codex CLI")
    sub.add_parser("setup", help="Initialize this project and install or upgrade its unmodified Skill")
    sub.add_parser("install-skill", help="Install the packaged skill in this project only")
    auto = sub.add_parser("auto", help="Configure draft generation on Stop and optionally PreCompact")
    auto.add_argument("mode", choices=["status", "on", "off"], nargs="?", default="status")
    auto.add_argument("--min-chars", type=int)
    auto.add_argument("--every-turns", type=int, default=0,
                      help="Also trigger after N unreviewed user messages (0 disables)")
    auto.add_argument("--before-compact", action="store_true", help="Start a pending draft before compaction")
    auto.add_argument("--on-change", action="store_true",
                      help="Also trigger on locally detected decisions or corrections below threshold")
    writes = sub.add_parser("auto-apply", help="Allow eligible future drafts to update this chat's memory")
    writes.add_argument("mode", choices=["status", "on", "off"], nargs="?", default="status")
    draft = sub.add_parser("draft", help="Manage one pending review per task")
    draft.add_argument("action", choices=["start", "show", "status", "apply", "discard", "audit"],
                       nargs="?", default="status")
    draft.add_argument("ticket", nargs="?")
    sub.add_parser("_worker").add_argument("ticket")
    sub.add_parser("_embed_worker").add_argument("ticket")
    prefs = sub.add_parser("embedding", help="Configure the project embedding model without uploading history")
    prefs.add_argument("mode", choices=("status", "set", "test"), nargs="?", default="status")
    prefs.add_argument("--model", help="Project default for set")
    prefs.add_argument("--send", action="store_true", help="Send only a fixed test phrase to the configured embedding endpoint")
    index = sub.add_parser("auto-embed", help="Manage background embedding for this chat")
    index.add_argument("mode", choices=("status", "on", "off", "retry"), nargs="?", default="status")
    index.add_argument("--send", action="store_true", help="Allow sending future messages on Stop")
    index.add_argument("--role", choices=("user", "assistant", "all"))
    index.add_argument("--model")
    sub.add_parser("backup", help="Encrypt one task for migration").add_argument("path", type=Path)
    restore = sub.add_parser("restore", help="Restore an encrypted backup as a new independent task")
    restore.add_argument("path", type=Path)
    restore.add_argument("--as", required=True, dest="destination")
    branch = sub.add_parser("branch", help="Create and merge independent topic chats")
    topic = branch.add_subparsers(dest="action", required=True)
    topic.add_parser("info")
    topic.add_parser("suggest").add_argument("query")
    start = topic.add_parser("start")
    start.add_argument("--only", nargs="+", required=True)
    start.add_argument("--topic", help="Include a short discussion goal in the opening prompt")
    topic.add_parser("join").add_argument("code")
    topic.add_parser("lookup").add_argument("key")
    merge = topic.add_parser("merge")
    merge.add_argument("child")
    merge.add_argument("--only", nargs="+")
    merge.add_argument("--apply", metavar="REVISION")
    merge.add_argument("--prefer-branch", action="store_true")
    trace = sub.add_parser("trace", help="Optional local tool and attachment references")
    trace.add_argument("action", choices=["index","on","off","status","search","clear"])
    trace.add_argument("query", nargs="?")
    sub.add_parser("doctor", help="Check capture coverage, index, citations and recorded Git state")
    sub.add_parser("checkpoint").add_argument("--repo", type=Path, default=Path.cwd())
    move = sub.add_parser("transfer", help="Prepare a single-use desktop handoff from this chat")
    mode = move.add_mutually_exclusive_group()
    mode.add_argument("--start-review", action="store_true",
                      help="Allow one pending batch to be sent to Codex for a proposal")
    mode.add_argument("--status", action="store_true", help="Check transfer state without syncing")
    mode.add_argument("--cancel", action="store_true", help="Revoke this chat's pending handoff")
    sub.add_parser("accept", help="Claim a transfer in a fresh chat").add_argument("code")
    snapshot = sub.add_parser("snapshot", help="Save a verified handoff or topic and print its path")
    snapshot.add_argument("--only", nargs="+")
    sub.add_parser("preview", help="Verify a full snapshot without taking over").add_argument("path", type=Path)
    sub.add_parser("resume", help="Bind current chat to a full snapshot").add_argument("path", type=Path)
    sub.add_parser("_capture", help="Internal Codex hook entry point")
    gaps_parser = sub.add_parser("gaps", help="Check all chats linked to this task for missing text")
    gaps_parser.add_argument("--repair", action="store_true",
                             help="Index complete missing lines locally without running models")
    include = sub.add_parser("include-followups", help="Queue selected old-chat messages for main review")
    include.add_argument("ids", nargs="+", type=int, help="followup_id values from local search")
    sub.add_parser("sync", help="Index the current local chat without waiting for a hook")
    sub.add_parser("ingest").add_argument("file", type=Path)
    find = sub.add_parser("search")
    find.add_argument("query")
    find.add_argument("--role", choices=("user", "assistant", "auto", "all"),
                      help="Filter by speaker, prioritize by question (auto, hybrid default), "
                           "or mix both (all, keyword default)")
    find.add_argument("--hybrid", action="store_true",
                      help="Send the query to the configured embedding endpoint and combine local vector and keyword hits")
    embed = sub.add_parser("embed", help="Preview task passages for embedding")
    embed.add_argument("--send", action="store_true",
                       help="Send selected task passages to the configured embedding endpoint for embedding")
    embed.add_argument("--limit", type=int, default=64, help="Maximum new passages (default 64)")
    embed.add_argument("--role", choices=("user", "assistant"))
    for command_parser in (embed, find):
        command_parser.add_argument("--model", help="Override project default")
    sub.add_parser("review", help="Send next batch to Codex CLI").add_argument("output", type=Path, nargs="?")
    sub.add_parser("apply").add_argument("plan", type=Path, nargs="?")
    sub.add_parser("list")
    sub.add_parser("pending", help="Inspect next review input locally")
    sub.add_parser("show").add_argument("key")
    summary = sub.add_parser("handoff")
    summary.add_argument("--only", nargs="+")
    summary.add_argument("--budget", type=int, default=2000)
    summary.add_argument("-o", type=Path, nargs="?", const=Path("."),
                         help="Write to a file. Omit filename for task-local HANDOFF.md or topic.md")
    argv = sys.argv[1:]
    # Keep the original 'relay.py DATABASE command ...' interface.
    if len(argv) > 1 and not argv[0].startswith("-") and argv[0] not in sub.choices and argv[1] in sub.choices:
        argv.insert(0, "--database")
    args = parser.parse_args(argv)
    os.umask(0o077)
    if args.command == "_capture":
        # Never inject transcript text, request another turn, or interrupt a user prompt.
        try:
            if args.project:
                project.capture(args.project.resolve(strict=True), json.load(sys.stdin), connect, ingest)
        except Exception as error:
            print(f"Relay capture skipped ({type(error).__name__})", file=sys.stderr)
        print("{}")
        return
    try:
        root = (args.project or (Path.cwd() if args.command in ("init", "setup")
                                 else project.locate(Path.cwd()))).resolve(strict=True)
        if args.command == "embedding":
            if args.task or args.database:
                parser.error("Use only --project for embedding settings")
            if (args.mode == "set") != bool(args.model):
                parser.error("Use --model only with embedding set --model MODEL")
            if (args.mode == "test") != args.send:
                parser.error("Use embedding test --send to send a fixed test phrase to the configured embedding endpoint")
            if args.mode == "set":
                embedding.set_model(root, args.model)
            target = embedding.resolve(root)
            result = embedding.status(root, target)
            if args.mode == "test":
                try:
                    embedding_client.encode([embedding.PROBE], target)
                except embedding_client.EmbeddingError as error:
                    parser.error(str(error))
                result["verified"] = True
            print(json.dumps(result, indent=2))
            return
        if args.command == "ui":
            from . import ui
            if args.database or not 0 <= args.port <= 65535:
                parser.error("Use project storage and a port in 0..65535")
            if args.stop and (args.task or args.port or args.no_open):
                parser.error("Use relay ui --stop without task, port or launch options")
            ui.serve(root, args.task, args.port, not args.no_open, stop=args.stop)
            return
        if args.command == "include-followups" and (args.database or args.task):
            parser.error("Include follow-ups only in the active chat")
        if args.command == "gaps":
            if args.database:
                parser.error("Gap checks require a project task")
            task = (storage.task_name(args.task) if args.task is not None
                    else desktop.binding(root, storage.choose_task())[0])
            print(json.dumps(gaps(root, task, repair=args.repair), indent=2))
            return
        if args.command == "setup":
            if args.task or args.database:
                parser.error("Use only --project for setup")
            skill = desktop.install_skill(root, upgrade=True)
            print(json.dumps(dict(project.configure(root, "init"), skill=str(skill)), indent=2))
            return
        if args.command == "restore":
            if args.task is not None or args.database is not None:
                parser.error("Use restore ARCHIVE --as NEW_TASK")
            print(json.dumps(portable.restore(root, args.path, args.destination, portable.password(),
                                              connect, index_message)))
            return
        if args.command in ("branch", "trace", "checkpoint", "doctor", "backup") and args.database:
            parser.error("This command needs a project task")
        if args.command == "branch" and args.action == "join":
            if args.task is not None:
                parser.error("Join a branch from the fresh chat only")
            print(json.dumps(branches.join(root, args.code, connect, _scan, ingest), ensure_ascii=False))
            return
        if args.command == "trace" and args.task is not None and args.action != "search":
            parser.error("Manage traces from the current chat only")
        if args.command in ("transfer", "accept"):
            if args.task is not None or args.database is not None:
                parser.error("Transfers require the current project conversation")
            if args.command == "accept":
                print(json.dumps(transfer.accept(root, args.code, connect, _scan, ingest),
                                 ensure_ascii=False, indent=2))
                return
            if args.status:
                print(json.dumps(transfer.status(root)))
                return
            if args.cancel:
                print(json.dumps(transfer.cancel(root)))
                return
            if not project.settings(root).get("enabled"):
                parser.error("Enable project capture before transferring this conversation")
        if args.command in ("install-skill", "auto", "preview", "resume"):
            if args.task or args.database:
                parser.error("Use only --project with this command")
            if args.command == "install-skill":
                print(desktop.install_skill(root))
            elif args.command == "auto":
                print(json.dumps(drafts.policy(root, args.mode, args.min_chars, args.on_change,
                                              every_turns=args.every_turns, before_compact=args.before_compact)))
            elif args.command == "preview":
                print(json.dumps(desktop.preview(root, args.path), ensure_ascii=False))
            else:
                print(json.dumps(desktop.resume(root, args.path, connect), ensure_ascii=False))
            return
        if args.command in management:
            if args.database or args.task:
                parser.error("Project actions accept --project, not --task or --database")
            report = project.configure(root, args.command)
            if args.command == "status" and args.check:
                report["current_chat"] = coverage(root)
                report["codex"] = project.check_hooks(root)
            report["skill"] = (root/".agents/skills/codex-relay/SKILL.md").is_file()
            report["auto_review"] = bool(report["enabled"] and project.settings(root).get("auto_review"))
            print(json.dumps(report, indent=2, ensure_ascii=False))
            return
        auto_sync = (args.command in ("snapshot", "handoff", "transfer") and args.task is None
                     and args.database is None and project.settings(root).get("enabled"))
        thread = None
        binding = None
        if args.command == "sync" or auto_sync:
            if args.database:
                parser.error("Use ingest for a custom database")
            thread = storage.choose_task()
            args.file = project.session_file(thread)
            with args.file.open("rb") as stream:
                meta = json.loads(stream.readline())["payload"]
            if meta["id"] != thread or not project.belongs_to(root, meta):
                parser.error("Current transcript is from a different project")
            if not auto_sync:
                args.command = "ingest"
    except (KeyError, ValueError, TypeError, OSError, AttributeError, sqlite3.Error, OverflowError) as error:
        parser.error(str(error))
    if args.database and (args.command in ("draft", "_worker", "snapshot", "embed", "auto-apply",
                                           "auto-embed", "_embed_worker")
                          or getattr(args, "hybrid", False)):
        parser.error("This command needs a project task database")
    if args.command == "auto-apply" and args.mode == "on" and args.task is not None:
        parser.error("Turn on automatic memory updates from the current chat only")
    if args.command == "auto-embed":
        if args.task is not None and args.mode in ("on", "retry"):
            parser.error("Enable or retry automatic embedding from the current chat only")
        if args.mode == "on" and not (args.send and args.role):
            parser.error("Choose --role user|assistant|all and confirm with --send")
        if args.mode != "on" and (args.send or args.role or args.model):
            parser.error("Use --send, --role and --model only with auto-embed on")
    if args.database is not None:
        if args.task is not None or args.project is not None:
            parser.error("Do not combine --database with --task or --project")
    else:
        try:
            task = storage.choose_task(args.task if args.task is not None else thread,
                                       getattr(args, "file", None))
            if thread and not auto_sync and args.task is not None:
                target = desktop.binding(root, thread)
                if not target[1]:
                    if target[0] != task:
                        raise ValueError("Cannot redirect a handed-off chat to another task")
                    binding = target
            if args.task is None:
                if args.command == "search":
                    task = desktop.binding(root, task)[0]
                elif thread:
                    binding = desktop.binding(root, thread)
                    if auto_sync and not binding[1]:
                        raise ValueError("Only the active chat can prepare a handoff")
                    task = binding[0]
                else:
                    task = desktop.route(root, task)
            args.database = storage.database_path(root, task,
                                                  create=(args.command == "ingest" or auto_sync)
                                                  and (not binding or binding[1]))
            if binding and not binding[1]:
                if not args.database.is_file():
                    raise ValueError("Missing original task database")
                print("Handed-off chat: indexing local follow-ups only.", file=sys.stderr)
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
            parser.error(str(error))
        if args.command == "ingest":
            print(f"Task: {task} ({args.database.parent})", file=sys.stderr)
    folder = args.database.parent
    if args.command == "review" and args.output is None:
        args.output = folder / "proposal.json"
    if args.command == "apply" and args.plan is None:
        args.plan = folder / "proposal.json"
    if args.command == "handoff" and args.o == Path("."):
        args.o = folder / ("topic.md" if args.only else "HANDOFF.md")
    if args.command != "ingest" and not auto_sync and not args.database.is_file():
        parser.error(f"Task database not found: {args.database}")
    db = connect(args.database)
    try:
        if auto_sync:
            added = ingest(db, args.file, thread, root=root, require_complete=True, binding=binding)
            if added and args.command != "transfer":
                print(f"Synced {added} messages. Review with relay pending before export.", file=sys.stderr)
        if args.command == "include-followups":
            print(json.dumps(include_followups(db, root, task, args.ids)))
        elif args.command == "backup":
            print(json.dumps(portable.backup(db, args.path, portable.password(confirm=True))))
        elif args.command == "branch":
            if args.action == "start":
                report = branches.start(db, root, task, args.only, args.topic)
            elif args.action == "suggest":
                report = branches.suggest(db, args.query)
            elif args.action == "lookup":
                report = branches.lookup(db, root, args.key)
            elif args.action == "info":
                report = branches.info(db, root, task)
            else:
                if args.apply and desktop.route(root, storage.choose_task()) != task:
                    parser.error("Apply a merge from the active parent conversation")
                report = branches.merge(db, root, task, args.child, args.only, args.apply,
                                        args.prefer_branch, scan=_scan)
            print(json.dumps(report, ensure_ascii=False, indent=2))
        elif args.command == "trace":
            print(json.dumps(diagnostics.trace(db, storage.choose_task(args.task), args.action,
                                               args.query, root, _scan), ensure_ascii=False, indent=2))
        elif args.command == "doctor":
            print(json.dumps(diagnostics.doctor(db, root, None if args.task else coverage(root)), indent=2))
        elif args.command == "checkpoint":
            print(json.dumps(diagnostics.checkpoint(db, root, args.repo), ensure_ascii=False, indent=2))
        elif args.command == "transfer":
            report = transfer.prepare(db, root, task, thread, start_review=args.start_review)
            print(json.dumps(dict(report, task=task, synced=added), ensure_ascii=False, indent=2))
        elif args.command == "_worker":
            drafts.run(db, root, args.ticket, task=task)
        elif args.command == "auto-apply":
            session = storage.choose_task() if args.task is None else None
            print(json.dumps(drafts.apply_policy(db, root, task, session, args.mode, coverage)))
        elif args.command == "_embed_worker":
            autoembed.run(db, root, task, args.ticket)
        elif args.command == "auto-embed":
            session = storage.choose_task() if args.task is None else None
            if args.mode == "on":
                autoembed.enable(db, root, session, args.role,
                                 args.model or embedding.default_model(root), coverage)
            elif args.mode == "off":
                autoembed.disable(db)
            elif args.mode == "retry":
                autoembed.retry(db, root, task, session)
            print(json.dumps(autoembed.status(db, root, task, session), indent=2))
        elif args.command == "draft":
            if args.action == "start":
                drafts.launch(db, root, task)
            if args.action in ("apply", "discard"):
                drafts.resolve(db, args.ticket, args.action == "apply")
            if args.action == "audit":
                info = drafts.audit(db)
            elif args.action == "show":
                info = drafts.inspect(db)
            else:
                info = drafts.stats(db)
            if args.action == "status" and args.task is None:
                info["current_chat"] = coverage(root)
                info["auto_apply"] = drafts.apply_policy(db, root, task, os.getenv("CODEX_THREAD_ID"))
            print(json.dumps(dict(info, task=task), indent=2, ensure_ascii=False))
        elif args.command == "snapshot":
            print(desktop.snapshot(db, folder, args.only))
        elif args.command == "ingest":
            print(ingest(db, args.file, thread, root=root if thread else None, binding=binding))
        elif args.command == "embed":
            report = semantic.build(db, embedding.resolve(root, args.model),
                                    send=args.send, limit=args.limit, role=args.role)
            print(json.dumps(report, indent=2))
        elif args.command == "search":
            model = embedding.resolve(root, args.model) if args.hybrid else embedding_client.DEFAULT_MODEL
            hits, warning = lookup(db, args.query, args.role, hybrid=args.hybrid, model=model)
            if warning:
                print(warning, file=sys.stderr)
            for hit in hits:
                print(json.dumps(hit, ensure_ascii=False))
        elif args.command == "pending":
            work = handoff.batch(db)
            print(json.dumps(work[1] if work else None, ensure_ascii=False, indent=2))
        elif args.command == "review":
            if args.output.exists():
                parser.error("Proposal already exists. Choose a new path.")
            plan = handoff.propose(db)
            if plan is None:
                print("Up to date")
            else:
                handoff.write_new(args.output, json.dumps(plan, ensure_ascii=False, indent=2))
                print(f"Review {args.output} before applying.")
                missing = handoff.check(db, plan)
                if missing:
                    print("Uncited user inputs (check with pending): " + ", ".join(missing))
        elif args.command == "apply":
            handoff.apply(db, json.loads(args.plan.read_text(encoding="utf8")))
        elif args.command == "list":
            print(json.dumps(handoff.current(db), ensure_ascii=False, indent=2))
        elif args.command == "show":
            print(json.dumps(handoff.evidence(db, args.key), ensure_ascii=False, indent=2))
        elif args.command == "handoff":
            text = handoff.render(db, args.only, args.budget)
            if args.o:
                handoff.write_new(args.o, text)
                print(args.o)
            else:
                print(text)
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, subprocess.TimeoutExpired,
            sqlite3.Error) as error:
        parser.error(str(error))
    finally:
        db.close()


if __name__ == "__main__":
    main()
