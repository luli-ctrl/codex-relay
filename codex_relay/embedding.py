"""A single project file for embeddings. Never return the raw file in status responses."""
from . import embedding_client as client, project, storage

CONFIG = ".codex-relay/embedding.json"
PROBE = "Codex Relay embedding check"


def document(model=client.DEFAULT_MODEL):
    return dict(api_url=client.DEFAULT_URL, api_key="", model=model, dimensions=client.DIM,
                batch_size=client.BATCH, timeout_seconds=20, extra_body={}, extra_headers={})


def _legacy(cfg):
    return (set(cfg) == {"provider", "model"} and cfg["provider"] == "siliconflow"
            and cfg["model"] in client.MODELS)


def _read(root):
    path = storage.private_root(root) / "embedding.json"
    if not path.is_symlink() and not path.exists():
        return document()
    try:
        data = project.read(path)
    except (OSError, ValueError, RecursionError):
        raise ValueError("Cannot read .codex-relay/embedding.json. Check the file and JSON.") from None
    return document(data["model"]) if _legacy(data) else data


def resolve(root, model=None):
    data = _read(root)
    if model is not None:
        data["model"] = model
    return client.parse(data)


def default_model(root):
    return resolve(root).model


def initialize(root):
    path = storage.private_root(root) / "embedding.json"
    if path.is_symlink():
        return
    if not path.exists():
        project.save(path, document())
        return
    # Only migrate the precise two-field format shipped in rc9.
    try:
        data = project.read(path)
    except (OSError, ValueError, RecursionError):
        return
    if _legacy(data):
        project.save(path, document(data["model"]))


def set_model(root, model):
    if not project.settings(root):
        raise ValueError("Run relay setup in this project first")
    data = _read(root)
    client.parse(data)
    data["model"] = model
    client.parse(data)
    project.save(root / CONFIG, data)


def last_hook_key(root):
    try:
        event = project.read(storage.private_root(root) / "last-capture.json")
    except (OSError, ValueError):
        return None
    flag = event.get("embedding_key_present")
    return flag if type(flag) is bool else None


def status(root, target=None):
    cfg = target or resolve(root)
    return dict(origin=cfg.origin, model=cfg.model, dimensions=cfg.dimensions,
                send_dimensions=cfg.send_dimensions, batch_size=cfg.batch_size,
                timeout_seconds=cfg.timeout_seconds, config=CONFIG, key_present=bool(cfg.api_key),
                last_hook_key_present=last_hook_key(root))
