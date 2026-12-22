"""Encrypted single-task exchange. Import data into a new schema, never run supplied SQL."""
import base64
from contextlib import closing
import getpass
import json
import math
import os
from pathlib import Path
import re
import secrets
import tempfile

from . import diagnostics, handoff, semantic, siliconflow, storage

MAGIC = b"CODEX-RELAY\x01"
LIMIT = 256 * 1024 * 1024


def _cipher(password, salt):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    except ImportError:
        raise ValueError("Install codex-relay[portable] for encrypted backups.") from None
    if len(password) < 12:
        raise ValueError("Use a passphrase of at least 12 characters.")
    key = Scrypt(salt=salt, length=32, n=2**16, r=8, p=1).derive(password.encode("utf8"))
    return AESGCM(key)


def password(confirm=False):
    value = os.getenv("RELAY_BACKUP_PASSWORD")
    if value:
        return value
    import sys
    if not sys.stdin.isatty():
        raise ValueError("Use a private terminal prompt or set RELAY_BACKUP_PASSWORD for this process.")
    value = getpass.getpass("Backup passphrase: ")
    if confirm and value != getpass.getpass("Repeat passphrase: "):
        raise ValueError("Passphrases differ.")
    return value


def backup(db, path, secret):
    if path.exists() or path.is_symlink():
        raise ValueError("Choose a new backup file.")
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    cipher = _cipher(secret, salt)
    with db:
        db.execute("BEGIN")
        if diagnostics.check_evidence(db):
            raise ValueError("Broken memory evidence. Run relay doctor.")
        items = handoff.current(db)
        linked = list(db.execute("""SELECT id,session,line,role,quote FROM linked_quotes
                                    WHERE id IN (SELECT source FROM memory)"""))
        messages = list(db.execute("SELECT rowid,session,line,role,body FROM messages ORDER BY rowid"))
        cursor, = db.execute("SELECT cursor FROM review_state").fetchone()
        vectors = []
        if semantic.has_index(db):
            vectors = [(profile, digest.hex(), base64.b64encode(vector).decode("ascii"))
                       for profile, digest, vector in db.execute("SELECT profile,digest,vector FROM embeddings")]
        data = dict(messages=messages, cursor=cursor, memory=items, quotes=linked, vectors=vectors)
        locks = handoff.locked_keys(db)
        if locks:
            data["locks"] = sorted(locks)
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf8")
    if len(payload) > LIMIT:
        raise ValueError("Task exceeds the 256 MiB portable data limit.")
    header = MAGIC + salt + nonce
    encrypted = cipher.encrypt(nonce, payload, header)
    _publish(path, lambda tmp: tmp.write_bytes(header + encrypted))
    return dict(messages=len(messages), reviewed=cursor, items=len(items), vectors=len(vectors))


def _publish(path, build):
    """Publish a finished file without replacing any concurrent creator."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".relay-")
    os.close(fd)
    tmp = Path(name)
    try:
        build(tmp)
        os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _read(path, secret):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > LIMIT + len(MAGIC) + 44:
        raise ValueError("Expected a regular Relay archive within the size limit.")
    blob = path.read_bytes()
    end = len(MAGIC) + 28
    if not blob.startswith(MAGIC) or len(blob) < end + 16:
        raise ValueError("Invalid backup format.")
    nonce = blob[end-12:end]
    cipher = _cipher(secret, blob[len(MAGIC):end-12])
    from cryptography.exceptions import InvalidTag
    try:
        data = json.loads(cipher.decrypt(nonce, blob[end:], blob[:end]))
    except (InvalidTag, ValueError, RecursionError):
        raise ValueError("Wrong passphrase or invalid backup.") from None
    if not isinstance(data, dict) or set(data) - {"locks"} != {"messages", "cursor", "memory", "quotes", "vectors"}:
        raise ValueError("Invalid task manifest.")
    return data


def _validate_message(session, line, role, text):
    storage.task_name(session)
    if (type(line) is not int or not 0 < line < 2**63 or role not in ("user", "assistant")
            or not isinstance(text, str)):
        raise ValueError("Invalid message record.")


def _restore(db, data, index):
    for n, (row, session, line, role, body) in enumerate(data["messages"], 1):
        _validate_message(session, line, role, body)
        if type(row) is not int or row != n:
            raise ValueError("Invalid message sequence.")
        body = siliconflow.redact(body)
        db.execute("INSERT INTO messages VALUES(?,?,?,?)", (session, line, role, body))
        index(db, n, role, body)
    cursor = data["cursor"]
    if type(cursor) is not int or not 0 <= cursor <= len(data["messages"]):
        raise ValueError("Invalid review boundary.")
    db.execute("UPDATE review_state SET cursor=?", (cursor,))
    for ref, session, line, role, text in data["quotes"]:
        _validate_message(session, line, role, text)
        if not re.fullmatch(r"ref\.[a-f0-9]{64}", ref):
            raise ValueError("Invalid linked quote.")
        db.execute("INSERT INTO linked_quotes VALUES(?,?,?,?,?)", (ref, session, line, role, text))
    for item in data["memory"]:
        if (not isinstance(item, dict) or set(item) != set(handoff.FIELDS)-{"action"}
                or not all(isinstance(v, str) for v in item.values())):
            raise ValueError("Invalid memory item.")
        source = item["source"]
        if not source.startswith("ref.") and not 0 < int(source.partition(".")[0]) <= cursor:
            raise ValueError("Evidence points outside reviewed data.")
        proof = handoff.resolve_source(db, item)
        handoff.validate(dict(messages=[proof["message"]], current=[]), [dict(item, action="ADD")])
        db.execute("INSERT INTO memory VALUES(:key,:kind,:value,:source,:quote)", item)
    keys = data.get("locks", [])
    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
        raise ValueError("Invalid memory locks")
    if not set(keys).issubset(item["key"] for item in data["memory"]) or len(keys) != len(set(keys)):
        raise ValueError("Unknown or duplicate locked memory")
    db.executemany("INSERT INTO memory_locks VALUES(?)", ((k,) for k in keys))
    if data["vectors"]:
        db.execute("""CREATE TABLE embeddings(profile TEXT, digest BLOB, vector BLOB NOT NULL,
                   PRIMARY KEY(profile,digest)) WITHOUT ROWID""")
        profiles = {semantic._profile(m) for m in siliconflow.MODELS}
        for profile, digest, string in data["vectors"]:
            vector = base64.b64decode(string, validate=True)
            if (profile not in profiles or not re.fullmatch("[a-f0-9]{64}", digest)
                    or len(vector) != semantic.VECTOR.size
                    or not math.isclose(math.hypot(*semantic.VECTOR.unpack(vector)), 1, abs_tol=1e-5)):
                raise ValueError("Invalid vector data.")
            db.execute("INSERT INTO embeddings VALUES(?,?,?)", (profile, bytes.fromhex(digest), vector))


def restore(root, path, task, secret, connect, index):
    dest = storage.database_path(root, task)
    if dest.parent.exists():
        raise ValueError("Task already exists. Choose a new ID.")
    data = _read(path, secret)
    storage.private_root(root, create=True)
    storage.database_path(root, task)  # reject symlinks before reserving the folder
    dest.parent.parent.mkdir(mode=0o700, exist_ok=True)
    dest.parent.mkdir(mode=0o700)

    def build(tmp):
        with closing(connect(tmp)) as db, db:
            _restore(db, data, index)

    try:
        _publish(dest, build)
    except BaseException:
        try:
            dest.parent.rmdir()
        except OSError:
            pass
        raise
    return dict(task=task, messages=len(data["messages"]), reviewed=data["cursor"],
                items=len(data["memory"]), vectors=len(data["vectors"]))
