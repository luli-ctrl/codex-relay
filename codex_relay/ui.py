"""Local, project-scoped memory browser. Changes require authenticated requests to explicit actions."""
from contextlib import closing, contextmanager
import hashlib
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import tempfile
import threading
import time
import webbrowser

from . import (__version__, autoembed, cli, desktop, drafts, embedding, handoff, project,
               semantic, embedding_client, storage)

ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/style.css": ("style.css", "text/css")}
PAGE = 20


@contextmanager
def database(path, write=False):
    if not path.is_file():
        raise ValueError("Missing database")
    mode = "rw" if write else "ro"
    with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if not write:
            db.execute("BEGIN")
        yield db


def tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def registry(root):
    sessions, parents = {}, {}
    path = desktop.registry(root)
    if path.is_file():
        with database(path) as db:
            names = tables(db)
            if "bindings" in names:
                sessions = {s: (t, bool(a)) for s, t, a in db.execute("SELECT session,task,active FROM bindings")}
            if "children" in names:
                parents = dict(db.execute("SELECT child,parent FROM children"))
    return sessions, parents


def catalog(root, default=None):
    folder = storage.private_root(root) / "tasks"
    if folder.is_symlink():
        raise ValueError("Invalid task directory")
    sessions, parents = registry(root)
    thread = os.environ.get("CODEX_THREAD_ID")
    selected = default or sessions.get(thread, (thread,))[0]
    tasks, skipped = [], 0
    for entry in folder.iterdir() if folder.is_dir() else ():
        if entry.name.startswith("."):
            continue
        try:
            path = storage.database_path(root, entry.name)
            with database(path) as db:
                goal = db.execute("SELECT value FROM memory WHERE kind='goal' ORDER BY key LIMIT 1").fetchone()
                first = goal or db.execute("SELECT body FROM messages WHERE role='user' "
                                           "ORDER BY rowid LIMIT 1").fetchone()
                count = db.execute("SELECT count(*) FROM memory").fetchone()[0]
                origin = (db.execute("SELECT parent FROM branch_origin").fetchone()
                          if "branch_origin" in tables(db) else None)
                tasks.append(dict(id=entry.name, count=count, updated=int(path.stat().st_mtime),
                                  title=mask(first[0])[:120] if first else "",
                                  parent=origin[0] if origin else parents.get(entry.name)))
        except (sqlite3.Error, ValueError, OSError):
            skipped += 1
    tasks.sort(key=lambda t: (-t["updated"], t["id"]))
    if selected not in {t["id"] for t in tasks}:
        selected = next((t["id"] for t in tasks if t["count"]), tasks[0]["id"] if tasks else None)
    return dict(tasks=tasks, selected=selected, project=root.name, version=__version__, skipped=skipped)


def overview(db, root, task):
    bindings, parents = registry(root)
    chats = {s: dict(id=s, count=n) for s, n in db.execute(
        "SELECT session,count(*) FROM messages GROUP BY session ORDER BY max(rowid) DESC")}
    for session, (owner, active) in bindings.items():
        if task == owner:
            chats.setdefault(session, dict(id=session, count=0))["active"] = active
    names = tables(db)
    followups = 0
    if "followups" in names:
        for sid, count in db.execute("SELECT session,count(*) FROM followups WHERE included_as IS NULL GROUP BY session"):
            chats.setdefault(sid, dict(id=sid, count=0))["count"] += count
            followups += count
    origin = (db.execute("SELECT parent,baseline FROM branch_origin").fetchone()
              if "branch_origin" in names else None)
    stats = drafts.stats(db) if "draft" in names else dict(state="idle", pending=0)
    locks = handoff.locked_keys(db)
    entries = [dict(m, locked=m["key"] in locks, revision=fingerprint([m, m["key"] in locks]))
               for m in handoff.current(db)]
    return dict(memory=entries, chats=list(chats.values()), followups=followups,
                parent=origin[0] if origin else parents.get(task),
                inherited=sorted(json.loads(origin[1])) if origin else [],
                children=sorted(c for c, p in parents.items() if p == task),
                state=stats["state"], pending=stats["pending"])


def history(db, params):
    words = cli.normalize(params.get("query", "")).split()
    if sum(map(len, words)) > 200:
        raise ValueError("Query too long")
    cursor = db.execute("SELECT cursor FROM review_state").fetchone()[0]
    records = []
    focus, session = params.get("focus"), params.get("session")
    if focus:
        rows = db.execute("""
            SELECT * FROM (
                SELECT rowid AS id,session,line,role,body FROM messages
                WHERE session=? AND rowid>=? ORDER BY rowid LIMIT 3
            ) UNION ALL SELECT * FROM (
                SELECT rowid AS id,session,line,role,body FROM messages
                WHERE session=? AND rowid<? ORDER BY rowid DESC LIMIT 2
            ) ORDER BY id DESC""", (session, focus, session, focus))
    else:
        rows = cli.message_rows(db, words, params.get("role"), session=session,
                                before=params.get("before"), after=cursor if params.get("pending") else 0,
                                scope="main" if params.get("pending") else
                                "followup" if params.get("followup") else "all")
    for row, session, line, role, body in rows:
        if words and not next(cli._matches(row, role, body, words), None):
            continue
        if len(records) == PAGE:
            return dict(messages=records, before=records[-1]["row"])
        parts = cli._user_parts(row, role, body)
        records.append(dict(row=row, session=session, line=line, role=role, pending=row > cursor,
                            followup=row < 0, followup_id=-row if row < 0 else None,
                            parts=parts or [dict(id=str(row), text=body)], unparsed=parts == []))
    return dict(messages=records, before=None)


def revision(db, info):
    # Include newer messages, even those outside the bounded proposal batch.
    last = db.execute("SELECT max(rowid) FROM messages").fetchone()[0]
    data = json.dumps([last, info], sort_keys=True).encode()
    return hashlib.sha256(data).hexdigest()


def proposal(db):
    info = drafts.inspect(db)
    if info["state"] not in ("idle", "running"):
        info["revision"] = revision(db, info)
    if "proposal" in info:
        batch = handoff.batch(db, through=info["through"])
        info["inputs"] = batch[1]["messages"] if batch else []
    return info


def decide(db, params):
    def verify(conn, info):
        if (info["state"] in ("idle", "running")
                or params.get("revision") != revision(conn, drafts.inspect(conn))):
            raise ValueError("Refresh before deciding")

    drafts.resolve(db, params.get("ticket"), params["action"] == "apply", verify=verify,
                   choices=params.get("choices"))
    return dict(ok=True)


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def lock_memory(db, params):
    key, target = params["key"], params["locked"]
    if type(target) is not bool:
        raise ValueError("Expected a lock state")
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS memory_locks(key TEXT PRIMARY KEY)")
        item = next((m for m in handoff.current(db) if m["key"] == key), None)
        locked = key in handoff.locked_keys(db)
        if not item or target == locked or params["revision"] != fingerprint([item, locked]):
            raise ValueError("Memory changed. Refresh.")
        if target:
            db.execute("INSERT INTO memory_locks VALUES(?)", (key,))
        else:
            db.execute("DELETE FROM memory_locks WHERE key=?", (key,))
    return dict(ok=True)


def settings(db, root, task, *, target_for_update=None):
    cfg = project.settings(root)
    bindings, _ = registry(root)
    owners = [sid for sid, (bound, active) in bindings.items() if bound == task and active]
    owner = owners[0] if len(owners) == 1 else None
    if not owners and task not in bindings:
        owner = task
    if owner and not db.execute("SELECT 1 FROM sources WHERE session=?", (owner,)).fetchone():
        owner = None
    names = tables(db)
    ready = {"auto_apply", "auto_embed", "draft", "embed_baseline"}.issubset(names)
    extract = drafts.policy(root, "status") if cfg else dict(
        enabled=False, min_chars=drafts.DEFAULT_CHARS, every_turns=0, on_change=False, before_compact=False)
    apply = drafts.apply_policy(db, root, task) if ready else dict(enabled=False)
    embed = autoembed.status(db, root, task) if ready else dict(enabled=False, state="off")
    stats = drafts.stats(db) if ready else {}
    try:
        target = target_for_update or embedding.resolve(root)
    except (OSError, ValueError):
        target = None  # Keep unrelated controls and the option to turn off uploads available.
    version = fingerprint([task, owner, cfg, apply, embed, stats, target.profile if target else None, db.execute(
        "SELECT task FROM review_state").fetchone()])
    return dict(owner=owner, initialized=bool(cfg), capture=bool(cfg.get("enabled")),
                ready=ready, extract=extract, apply=apply, embed=embed, revision=version,
                turns=stats.get("pending_turns", 0), chars=stats.get("pending_chars", 0),
                default_model=target.model if target else None,
                origin=target.origin if target else None,
                dimensions=target.dimensions if target else None,
                key_present=bool(target and target.api_key),
                last_hook_key_present=embedding.last_hook_key(root))


def vector_scope(root, params):
    target = embedding.resolve(root)
    role = params["role"]
    if params["model"] != target.model or role not in ("user", "assistant", "all"):
        raise ValueError("Invalid model or role")
    return target, role


def vector_status(db, params, model, role):
    progress = semantic.build(db, model, role=None if role == "all" else role, send=False)
    return dict(total=progress["unique_passages"], missing=progress["remaining"])


def vector_preview(db, params, model, role):
    """Build a small, locally filtered page. Never send browser-supplied text."""
    offset = params.get("offset", 0)
    if type(offset) is not int or offset < 0:
        raise ValueError("Invalid start")
    seen = semantic._cached(db, semantic._profile(model))
    page, count = [], 0
    for row, session, line, speaker, body in db.execute(
            "SELECT rowid,session,line,role,body FROM messages WHERE ?='all' OR role=? ORDER BY rowid",
            (role, role)):
        parts = semantic._parts(row, speaker, body)
        if not autoembed.eligible_parts(parts) or any(
                mask(part.get(k, "")) != part.get(k, "") for part in parts for k in ("text", "selection")):
            continue
        for digest, text, _ in semantic.chunks(row, session, line, speaker, parts):
            if digest in seen or mask(text) != text:
                continue
            seen.add(digest)
            if offset <= count < offset + model.batch_size:
                page.append(dict(digest=digest.hex(), role=speaker, session=session, line=line, text=text))
            count += 1
    identity = db.execute("SELECT task FROM review_state").fetchone()[0]
    return dict(items=page, available=count, limit=model.batch_size,
                origin=model.origin, revision=fingerprint([identity, model.profile, role, offset, page]))


_vector_lock = threading.Lock()


def fill_vectors(db, params, model, role):
    chosen = params["selected"]
    if (params.get("send") is not True or not isinstance(chosen, list)
            or not 1 <= len(chosen) <= model.batch_size or len(set(chosen)) != len(chosen)):
        raise ValueError("Select and confirm individual passages")
    with _vector_lock:
        with db:
            db.execute("BEGIN")
            page = vector_preview(db, params, model, role)
            selected = [(bytes.fromhex(i["digest"]), i["text"])
                        for i in page["items"] if i["digest"] in chosen]
            if params["revision"] != page["revision"] or len(selected) != len(chosen):
                raise ValueError("Check the preview again")
        try:
            semantic.store_batch(db, model, selected)
        except embedding_client.MissingKey:
            return dict(error="missing_key")
        except embedding_client.EmbeddingError:
            return dict(error="provider")
    return dict(added=len(selected))


_settings_lock = threading.Lock()


def configure(db, root, task, params):
    """One confirmed action at a time, scoped to the owner shown to the user."""
    with _settings_lock:
        target = (embedding.resolve(root) if params.get("feature") == "embed"
                  and params.get("enabled") is True else None)
        current = settings(db, root, task, target_for_update=target)
        owner = current["owner"]
        if (params["revision"] != current["revision"] or params["owner"] != owner
                or params.get("confirm") is not True):
            raise ValueError("Refresh and confirm the current settings")
        name, enabled = params["feature"], params["enabled"]
        if type(enabled) is not bool or name not in ("extract", "apply", "embed"):
            raise ValueError("Unknown automation setting")
        mode = "on" if enabled else "off"
        if name == "extract":
            if enabled:
                minimum, turns = params["min_chars"], params["every_turns"]
                change, compact = params["on_change"], params["before_compact"]
                if (type(minimum) is not int or not 1 <= minimum <= 10000000
                        or type(turns) is not int or not 0 <= turns <= 10000
                        or type(change) is not bool or type(compact) is not bool):
                    raise ValueError("Invalid trigger")
                drafts.policy(root, mode, minimum, change, every_turns=turns, before_compact=compact)
            else:
                drafts.policy(root, mode)
        else:
            if not current["ready"] or (enabled and (not owner or desktop.route(root, owner) != task)):
                raise ValueError("Sync the active chat before enabling automation")

            def check(project_root):
                if desktop.route(project_root, owner) != task:
                    raise ValueError("Ownership changed")
                return cli.coverage(project_root, session=owner)

            if name == "apply":
                drafts.apply_policy(db, root, task, owner, mode, check)
            elif enabled:
                role, model = params["role"], params["model"]
                if (params.get("send") is not True or role not in ("user", "assistant", "all")
                        or model != target.model):
                    raise ValueError("Confirm the provider and scope")
                autoembed.enable(db, root, owner, role, target, check)
            else:
                autoembed.disable(db)
    return dict(ok=True)


def dispatch(root, default, params):
    action = params["action"]
    if action == "catalog":
        return catalog(root, default)
    task = params["task"]
    path = storage.database_path(root, task)
    if action in ("gaps", "repair"):
        return cli.gaps(root, task, repair=action == "repair")
    write = action in ("apply", "discard", "configure", "lock", "fill_vectors")
    with database(path, write) as db:
        if action == "settings":
            return settings(db, root, task)
        if action == "configure":
            return configure(db, root, task, params)
        if action in ("vector_preview", "fill_vectors", "vectors"):
            handler = {"vector_preview": vector_preview, "fill_vectors": fill_vectors, "vectors": vector_status}
            return handler[action](db, params, *vector_scope(root, params))
        if action == "lock":
            return lock_memory(db, params)
        if action == "overview":
            return overview(db, root, task)
        if action == "history":
            return history(db, params)
        if action == "evidence":
            return handoff.evidence(db, params["key"])
        if action == "proposal":
            return proposal(db)
        if write:
            return decide(db, params)
    raise ValueError("Unknown request")


def mask(value):
    if isinstance(value, str):
        return re.sub(r"(?i)(\b(?:relay\s+)?(?:accept|branch\s+join)\s+)[a-f0-9]{32}\b",
                      r"\1[REDACTED]", embedding_client.redact(value))
    if isinstance(value, dict):
        return {k: mask(v) for k, v in value.items()}
    if isinstance(value, list):
        return [mask(v) for v in value]
    return value


class BrowserServer(ThreadingHTTPServer):
    # Drain in-flight reviews before exit. Bound speculative browser connections.
    daemon_threads = False
    timeout = 0.25
    grace = 15
    lease = 300

    def __init__(self, address, handler):
        super().__init__(address, handler)
        self.lock = threading.Lock()
        self.tabs = {}
        self.deadline = None
        self.stopping = threading.Event()

    def presence(self, action, tab=None):
        with self.lock:
            now = time.monotonic()
            if action == "reopen":
                self.deadline = now + self.lease
                return
            if not isinstance(tab, str) or not re.fullmatch("[a-f0-9]{32}", tab):
                raise ValueError("Invalid tab")
            if action == "leave":
                self.tabs.pop(tab, None)
                if not self.tabs:
                    self.deadline = now + self.grace
            else:
                self.tabs[tab] = now + self.lease
                self.deadline = None

    def expired(self):
        with self.lock:
            now = time.monotonic()
            self.tabs = {k: t for k, t in self.tabs.items() if t > now}
            return not self.tabs and (self.deadline is None or now >= self.deadline)

    def run(self, launch):
        # --no-open can wait indefinitely for its first browser to connect.
        self.deadline = time.monotonic() + self.lease if launch else float("inf")
        while not self.stopping.is_set() and not self.expired():
            self.handle_request()


class Handler(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *args):
        pass  # Keep chat contents and access information out of terminal logs.

    def reply(self, status, body=b"", mime="text/plain"):
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; form-action 'none'")
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        return self.headers.get("Host") == self.server.authority

    def do_GET(self):
        if not self.local() or self.path not in ASSETS:
            return self.reply(404)
        name, mime = ASSETS[self.path]
        self.reply(200, (Path(__file__).parent / "web" / name).read_bytes(), mime)

    def do_POST(self):
        if (not self.local() or self.path != "/api"
                or self.headers.get("Origin") != "http://" + self.server.authority
                or self.headers.get_content_type() != "application/json"
                or not secrets.compare_digest(self.headers.get("Authorization", "").encode(),
                                              ("Bearer " + self.server.token).encode())):
            return self.reply(403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 262144:
                return self.reply(400)
            params = json.loads(self.rfile.read(size))
            action = params["action"]
            if action == "stop":
                try:
                    return self.reply(200, b'{"ok":true}', "application/json")
                finally:
                    self.server.stopping.set()
            if action in ("heartbeat", "leave", "reopen"):
                self.server.presence(action, params.get("tab"))
                return self.reply(200, b'{"ok":true}', "application/json")
            result = dispatch(self.server.root, self.server.default, params)
            body = json.dumps(mask(result), ensure_ascii=False).encode()
        except (KeyError, AttributeError, TypeError, ValueError, OverflowError, RecursionError, sqlite3.Error, OSError):
            return self.reply(409)
        self.reply(200, body, "application/json")


def server(root, default=None, port=0):
    if default is not None and not storage.database_path(root, default).is_file():
        raise ValueError("Task not found")
    if not storage.private_root(root).is_dir():
        raise ValueError("Open a Relay project or run relay setup first")
    httpd = BrowserServer(("127.0.0.1", port), Handler)
    httpd.root, httpd.default = root, default
    httpd.authority = "127.0.0.1:" + str(httpd.server_port)
    httpd.token = secrets.token_urlsafe(32)
    httpd.url = "http://" + httpd.authority + "/#" + httpd.token
    return httpd


def runtime(root):
    """Keep the endpoint capability out of the project and its backups."""
    folder = Path(tempfile.gettempdir()) / ("codex-relay-ui-" + str(getattr(os, "getuid", lambda: 0)()))
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("Unsafe UI runtime directory")
    if os.name != "nt" and (folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077):
        raise ValueError("Expected a private UI runtime directory")
    return folder / hashlib.sha256(os.fsencode(os.path.normcase(root))).hexdigest()


def running(lock):
    # The first process holds a SQLite write reservation for the server lifetime.
    # The OS releases it even on an unclean exit. No task database is locked.
    try:
        lock.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        if "locked" not in str(exc):
            raise
        return True
    return False


def contact(path, action):
    for _ in range(20):
        if path.exists():
            break
        time.sleep(0.05)
    data = project.read(path)
    port, token = data.get("port"), data.get("token")
    if (not isinstance(port, int) or not 0 < port <= 65535
            or not isinstance(token, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", token)):
        raise ValueError("UI is starting or stopping. Retry in a moment.")
    origin = "http://127.0.0.1:" + str(port)
    try:
        with closing(HTTPConnection("127.0.0.1", port, timeout=2)) as conn:
            conn.request("POST", "/api", json.dumps(dict(action=action)),
                         {"Origin": origin, "Authorization": "Bearer " + token,
                          "Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200 or response.read(32) != b'{"ok":true}':
                raise ValueError("Unexpected UI response")
    except (OSError, HTTPException) as exc:
        raise ValueError("Cannot reach the running browser. Retry or use Ctrl+C in its terminal.") from exc
    return port, origin + "/#" + token


def show(url, default, launch):
    if default:
        url += ":" + default
    print("Codex Relay · 私密链接，请勿转发\n" + url, flush=True)
    if launch:
        webbrowser.open(url)


def serve(root, default, port, launch, *, stop=False):
    if not storage.private_root(root).is_dir():
        raise ValueError("Open a Relay project or run relay setup first")
    if default is not None and not storage.database_path(root, default).is_file():
        raise ValueError("Task not found")
    base = runtime(root)
    path = base.with_suffix(".json")
    with closing(sqlite3.connect(base.with_suffix(".lock"), timeout=0)) as lock:
        if running(lock):
            current, url = contact(path, "stop" if stop else "reopen")
            if stop:
                lock.execute("PRAGMA busy_timeout=5000")
                if running(lock):
                    raise ValueError("Still shutting down. Please check again.")
                print("本工程记忆库服务已关闭。")
            else:
                if port and current != port:
                    raise ValueError("UI already running on another port. Use relay ui --stop first.")
                print("已复用本工程的记忆库，关闭服务请在页面操作或运行 relay ui --stop。")
                show(url, default, launch)
            return
        path.unlink(missing_ok=True)
        if stop:
            print("本工程没有正在运行的记忆库服务。")
            return
        try:
            with server(root, default, port) as httpd:
                project.save(path, dict(port=httpd.server_port, token=httpd.token))
                print("关闭服务可点击页面右上角「关闭服务」、在此按 Ctrl+C，或运行 relay ui --stop。")
                show(httpd.url, default, launch)
                httpd.run(launch)
        except KeyboardInterrupt:
            pass
        finally:
            path.unlink(missing_ok=True)
        print("记忆库服务已关闭，端口已释放。")
