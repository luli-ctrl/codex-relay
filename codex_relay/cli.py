"""Experimental local index. Use one database per task."""
import argparse
from contextlib import closing, nullcontext
import hashlib
import json
import os
import subprocess
import sys
from . import __version__, desktop, drafts, storage, handoff, project, semantic, siliconflow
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
        CREATE VIRTUAL TABLE IF NOT EXISTS terms USING fts5(pairs, content='', detail=none);
    """)
    handoff.setup(db)
    drafts.setup(db)
    return db


def _scan(db, path, expected_session=None, *, root=None, write=False):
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
        state = None
        if db is not None:
            state = db.execute("SELECT pos,line,digest FROM sources WHERE session=?", (session,)).fetchone()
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
            if not write:
                continue
            body = siliconflow.redact(body)
            row = db.execute("INSERT INTO messages VALUES(?,?,?,?)",
                             (session, line, role, body)).lastrowid
            parts = _user_parts(row, role, body)
            if parts:
                # Index decoded JSON text, including Unicode escaped by the client.
                body = "\n".join(p.get(k, "") for p in parts for k in ("text", "selection"))
            db.execute("INSERT INTO terms(rowid,pairs) VALUES(?,?)",
                       (row, " ".join(set(grams(body)))))
        if write:
            db.execute("INSERT OR REPLACE INTO sources VALUES(?,?,?,?)",
                       (session, pos, line, digest.hexdigest()))
        return added, users, incomplete


def ingest(db, path, expected_session=None, *, root=None, require_complete=False):
    with db:
        db.execute("BEGIN IMMEDIATE")
        added, _, incomplete = _scan(db, path, expected_session, root=root, write=True)
    if require_complete and incomplete:
        raise ValueError("Transcript ends with an incomplete line. Retry after it finishes writing.")
    return added


def coverage(root):
    """Compare just this conversation to its routed index, without copying or indexing text."""
    if not os.getenv("CODEX_THREAD_ID"):
        return dict(state="no_current_chat")
    try:
        session = storage.choose_task()
        task = desktop.route(root, session)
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
                    partial_line=partial)
    except (KeyError, TypeError, ValueError, AttributeError, OSError, sqlite3.Error) as error:
        # Never include raw transcript data in status output.
        return dict(state="unavailable", reason=type(error).__name__)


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


def search(db, query, role=None, limit=10):
    words = normalize(query).split()
    if not words:
        raise ValueError("Empty query")
    tokens = sorted({g for w in words for g in grams(w)})
    sql = "SELECT m.rowid,session,line,role,body FROM messages m"
    args = []
    filters = []
    if tokens:
        sql += " JOIN terms t ON t.rowid=m.rowid"
        filters.append("terms MATCH ?")
        args.append(" AND ".join(tokens))
    if role:
        filters.append("role=?")
        args.append(role)
    if filters:
        sql += " WHERE " + " AND ".join(filters)
    sql += " ORDER BY " + ("rank, " if tokens else "") + "m.rowid DESC"
    for row, session, line, source, body in db.execute(sql, args):
        for match in _matches(row, source, body, words):
            yield dict(session=session, line=line, role=source, **match)
            limit -= 1
            if limit <= 0:
                return


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--project", type=Path, help="Codex workspace (default: working directory)")
    parser.add_argument("--task", help="Explicitly select an existing task or name a new one")
    parser.add_argument("--database", type=Path, help="Legacy custom database path")
    sub = parser.add_subparsers(dest="command", required=True)
    management = {"init": "Enable project-local capture", "enable": "Restore local hooks",
                  "disable": "Stop local capture without removing history",
                  "status": "Show hook configuration and last local capture"}
    for name, help_text in management.items():
        command_parser = sub.add_parser(name, help=help_text)
        if name == "status":
            command_parser.add_argument("--check", action="store_true",
                                        help="Inspect live hook discovery and trust using Codex CLI")
    sub.add_parser("install-skill", help="Install the packaged skill in this project only")
    auto = sub.add_parser("auto", help="Configure automatic draft generation on Stop")
    auto.add_argument("mode", choices=["status", "on", "off"], nargs="?", default="status")
    auto.add_argument("--min-chars", type=int)
    draft = sub.add_parser("draft", help="Manage one pending review per task")
    draft.add_argument("action", choices=["start", "show", "status", "apply", "discard"],
                       nargs="?", default="status")
    draft.add_argument("ticket", nargs="?")
    sub.add_parser("_worker").add_argument("ticket")
    snapshot = sub.add_parser("snapshot", help="Save a verified handoff or topic and print its path")
    snapshot.add_argument("--only", nargs="+")
    sub.add_parser("preview", help="Verify a full snapshot without taking over").add_argument("path", type=Path)
    sub.add_parser("resume", help="Bind current chat to a full snapshot").add_argument("path", type=Path)
    sub.add_parser("_capture", help="Internal Codex hook entry point")
    sub.add_parser("sync", help="Index the current local chat without waiting for a hook")
    sub.add_parser("ingest").add_argument("file", type=Path)
    find = sub.add_parser("search")
    find.add_argument("query")
    find.add_argument("--role", choices=("user", "assistant"))
    find.add_argument("--hybrid", action="store_true",
                      help="Send the query to SiliconFlow and combine local vector and keyword hits")
    embed = sub.add_parser("embed", help="Preview task passages for SiliconFlow indexing")
    embed.add_argument("--send", action="store_true",
                       help="Send selected task passages to SiliconFlow for embedding")
    embed.add_argument("--limit", type=int, default=64, help="Maximum new passages (default 64)")
    embed.add_argument("--role", choices=("user", "assistant"))
    for command_parser in (embed, find):
        command_parser.add_argument("--model", choices=siliconflow.MODELS,
                                    default=siliconflow.DEFAULT_MODEL)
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
        root = (args.project or (Path.cwd() if args.command == "init"
                                 else project.locate(Path.cwd()))).resolve(strict=True)
        if args.command in ("install-skill", "auto", "preview", "resume"):
            if args.task or args.database:
                parser.error("Use only --project with this command")
            if args.command == "install-skill":
                print(desktop.install_skill(root))
            elif args.command == "auto":
                print(json.dumps(drafts.policy(root, args.mode, args.min_chars)))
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
        auto_sync = (args.command in ("snapshot", "handoff") and args.task is None
                     and args.database is None and project.settings(root).get("enabled"))
        thread = None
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
    except (KeyError, ValueError, TypeError, OSError, AttributeError, sqlite3.Error) as error:
        parser.error(str(error))
    if args.database and (args.command in ("draft", "_worker", "snapshot", "embed")
                          or getattr(args, "hybrid", False)):
        parser.error("This command needs a project task database")
    if args.database is not None:
        if args.task is not None or args.project is not None:
            parser.error("Do not combine --database with --task or --project")
    else:
        try:
            task = storage.choose_task(args.task if args.task is not None else thread,
                                       getattr(args, "file", None))
            if args.task is None:
                task = desktop.route(root, task)
            args.database = storage.database_path(root, task,
                                                  create=args.command == "ingest" or auto_sync)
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
            added = ingest(db, args.file, thread, root=root, require_complete=True)
            if added:
                print(f"Synced {added} messages. Review with relay pending before export.", file=sys.stderr)
        if args.command == "_worker":
            drafts.run(db, root, args.ticket)
        elif args.command == "draft":
            if args.action == "start":
                drafts.launch(db, root, task)
            if args.action in ("apply", "discard"):
                drafts.resolve(db, args.ticket, args.action == "apply")
            info = drafts.inspect(db) if args.action == "show" else drafts.stats(db)
            if args.action == "status" and args.task is None:
                info["current_chat"] = coverage(root)
            print(json.dumps(dict(info, task=task), indent=2, ensure_ascii=False))
        elif args.command == "snapshot":
            print(desktop.snapshot(db, folder, args.only))
        elif args.command == "ingest":
            print(ingest(db, args.file, thread, root=root if thread else None))
        elif args.command == "embed":
            report = semantic.build(db, args.model, send=args.send, limit=args.limit, role=args.role)
            print(json.dumps(report, indent=2))
        elif args.command == "search":
            hits = search(db, args.query, args.role, limit=30 if args.hybrid else 10)
            if args.hybrid:
                hits, warning = semantic.hybrid(db, args.query, list(hits), args.role, args.model)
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
