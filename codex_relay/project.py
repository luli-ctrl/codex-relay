"""Register and remove only this workspace's local capture hooks."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading

from . import desktop, storage

EVENTS = ("UserPromptSubmit", "Stop", "PreCompact", "SessionEnd")
SETTINGS = ".codex-relay/config.json"


def locate(cwd):
    cwd = Path(cwd).resolve()
    return next((p for p in (cwd, *cwd.parents) if (p/SETTINGS).is_file()), cwd)


def read(path):
    if path.is_symlink():
        raise ValueError(f"Refusing symlink: {path}")
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object at {path}")
    return data


def save(path, data):
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if path.is_symlink():
        raise ValueError(f"Refusing symlink: {path}")
    f = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf8")
    tmp = Path(f.name)
    try:
        with f:
            f.write(payload)
        if path.exists():
            tmp.chmod(path.stat().st_mode & 0o777)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _entrypoint(project):
    script = Path(sys.argv[0]).absolute()
    argv = [str(script)]
    if script.suffix == ".py":
        argv.insert(0, sys.executable)
    return argv + ["--project", str(project)]


def spawn_worker(root, task, command, ticket):
    argv = _entrypoint(root) + ["--task", task, command, ticket]
    env = dict(os.environ, RELAY_WORKER="1")
    env.pop("CODEX_THREAD_ID", None)
    env.pop("RELAY_BACKUP_PASSWORD", None)
    if command != "_embed_worker":
        env.pop("SILICONFLOW_API_KEY", None)
    subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True, cwd=root, env=env)


def hook_command(project):
    argv = _entrypoint(project) + ["_capture"]
    return subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)


def group(command, event):
    # Codex CLI 0.147 skips async hooks completely. Keep inference out of this path.
    handler = dict(type="command", command=command, timeout=3)
    return {"hooks": [handler]}


def settings(project):
    cfg = read(storage.private_root(project)/"config.json")
    if cfg and (cfg.get("format") != 1 or not isinstance(cfg.get("command"), str)):
        raise ValueError("Unrecognized Relay config. Leaving it untouched.")
    return cfg


def configure(project, action):
    cfg = settings(project)
    hook_file = project/".codex/hooks.json"
    if hook_file.parent.is_symlink():
        raise ValueError("Refusing symlinked .codex directory")
    doc = read(hook_file)
    hooks = doc.setdefault("hooks", {})
    if not isinstance(hooks, dict) or any(not isinstance(hooks.get(k, []), list) for k in EVENTS):
        raise ValueError("Unexpected hooks.json structure. Leaving it untouched.")
    for k in EVENTS:
        for item in hooks.get(k, []):
            if (not isinstance(item, dict) or not isinstance(item.get("hooks"), list)
                    or not all(isinstance(h, dict) for h in item["hooks"])):
                raise ValueError(f"Invalid {k} hook group. Leaving it untouched.")
    old = cfg.get("command")
    command = hook_command(project)
    active = sum(group(old, k) in hooks.get(k, []) for k in EVENTS) if old else 0
    if action == "status":
        return dict(project=str(project), initialized=bool(cfg), enabled=bool(cfg.get("enabled")),
                    registered=active, expected=len(EVENTS), trust="check /hooks in Codex",
                    last_capture=read(project/".codex-relay/last-capture.json"))
    if not cfg and action != "init":
        raise ValueError("Project not initialized. Run relay init first.")
    enabled = action != "disable"
    before = json.dumps(doc)
    for event in EVENTS:
        groups = hooks.get(event, [])
        if old:
            groups = [g for g in groups if g != group(old, event)]
        if enabled:
            if any(h.get("command") and h.get("command") in {command, old}
                   for g in groups for h in g.get("hooks", [])):
                raise ValueError(f"Conflicting custom hook for {event}. Check {hook_file}")
            groups.append(group(command, event))
        if groups:
            hooks[event] = groups
        elif event in hooks and hooks[event]:
            del hooks[event]
    root = storage.private_root(project, create=True)
    hook_file.parent.mkdir(mode=0o700, exist_ok=True)
    # Fail closed on a partial update. A cached hook also checks this flag on every run.
    new = dict(cfg, format=1, enabled=enabled, command=command if enabled else old)
    if not enabled:
        # Never resume automatic uploads across an interval with capture disabled.
        new["review_epoch"] = cfg.get("review_epoch", 0) + 1
        new["embed_epoch"] = cfg.get("embed_epoch", 0) + 1
        save(root/"config.json", new)
        desktop.revoke_transfers(project)
    if json.dumps(doc) != before:
        save(hook_file, doc)
    if action == "init":
        from . import embedding
        embedding.initialize(project)
    if enabled and cfg != new:
        save(root/"config.json", new)
    return configure(project, "status")


def session_file(session):
    home = Path(os.environ.get("CODEX_HOME") or Path.home()/".codex")
    paths = list((home/"sessions").glob(f"*/*/*/rollout-*-{storage.task_name(session)}.jsonl"))
    if len(paths) != 1:
        raise ValueError("Cannot find a unique local transcript. Supply a path with ingest.")
    return paths[0]


def belongs_to(root, payload):
    cwd = Path(payload["cwd"])
    if not cwd.is_absolute():
        return False
    cwd = cwd.resolve()
    if not cwd.is_relative_to(root):
        return False
    # A nested Relay workspace owns its own conversations, even when disabled.
    while cwd != root:
        if (cwd/SETTINGS).is_file():
            return False
        cwd = cwd.parent
    return True


def capture(project, event, connect, ingest):
    name = event.get("hook_event_name")
    if name not in EVENTS or event.get("agent_id") or os.getenv("RELAY_WORKER"):
        return
    cfg = settings(project)
    if not cfg.get("enabled") or cfg.get("command") != hook_command(project):
        return
    cwd = Path(event["cwd"]).resolve()
    if not cwd.is_relative_to(project) or locate(cwd) != project:
        return
    session = storage.task_name(event["session_id"])
    result = dict(event=name, session=session, time=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    try:
        if event.get("transcript_path"):
            path = Path(event["transcript_path"])
        else:
            try:
                path = session_file(session)
            except ValueError:
                result["status"] = "no_transcript"
                return
            result["source"] = "session_id"
        if not path.is_absolute() or not path.is_file():
            result["status"] = "not_yet_available"
            return
        with path.open("rb") as stream:
            meta = json.loads(stream.readline())
        payload = meta["payload"]
        if (meta["type"] != "session_meta" or payload["id"] != session or
                not belongs_to(project, payload)):
            result["status"] = "source_mismatch"
            return
        if not settings(project).get("enabled"):
            return
        task, active = desktop.binding(project, session)
        database = storage.database_path(project, task, create=active)
        if not active and not database.is_file():
            raise ValueError("Missing original task database")
        with closing(connect(database)) as db:
            result["added"] = ingest(db, path, expected_session=session, root=project,
                                     binding=(task, active))
            result["status"] = "indexed" if active else "followup"
            if not active:
                return
            if name == "Stop":
                from . import autoembed
                autoembed.launch(db, project, task, session)
            if name in ("Stop", "PreCompact") and cfg.get("auto_review"):
                from . import drafts
                drafts.launch(db, project, task, automatic=True, compact=name == "PreCompact")
    except Exception as error:
        result.update(status="error", reason=type(error).__name__)
        raise
    finally:
        if "status" in result:
            from . import embedding
            try:
                result["embedding_key_present"] = bool(embedding.resolve(project).api_key)
            except (OSError, ValueError, RecursionError):
                result["embedding_key_present"] = None
            save(project/".codex-relay/last-capture.json", result)


def check_hooks(root):
    """Ask the installed CLI about actual discovery. Never change hook trust."""
    command = settings(root).get("command")
    if not command:
        return {"detected": 0, "events": {}}
    with subprocess.Popen(["codex", "app-server", "--stdio"], cwd=root,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, encoding="utf8") as proc:
        timer = threading.Timer(10, proc.kill)
        timer.start()

        def rpc(method, params, req_id=None):
            req = dict(method=method, params=params)
            if req_id is not None:
                req["id"] = req_id
            proc.stdin.write(json.dumps(req) + "\n")
            proc.stdin.flush()
            if req_id is None:
                return
            for line in proc.stdout:
                if not line.strip():
                    continue
                response = json.loads(line)
                if response.get("id") == req_id:
                    if "error" in response:
                        raise ValueError(f"Codex rejected {method}. Check CLI compatibility.")
                    return response["result"]
            raise ValueError(f"No response to {method} from Codex")

        try:
            rpc("initialize", dict(clientInfo=dict(name="relay_check", version="1"),
                                   capabilities=dict(experimentalApi=True)), 1)
            rpc("initialized", {})
            response = rpc("hooks/list", dict(cwds=[str(root)]), 2)
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
    row = response["data"][0]
    found = [h for h in row["hooks"] if h.get("command") == command
             and h.get("sourcePath") == str(root/".codex/hooks.json")]
    return dict(detected=len(found), events={
        h["eventName"]: h.get("trustStatus", "unknown") if h.get("enabled") else "disabled"
        for h in found}, warnings=row.get("warnings", []), errors=row.get("errors", []))
