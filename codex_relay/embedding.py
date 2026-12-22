"""Non-secret, project-local embedding preferences. Never infer permission to send."""

from . import project, siliconflow as sf, storage

CONFIG = ".codex-relay/embedding.json"
PROBE = "Codex Relay embedding check"


def document(model):
    if model not in sf.MODELS:
        raise ValueError("Unsupported embedding model. Use relay embedding --help.")
    return {"provider": "siliconflow", "model": model}


def default_model(root):
    path = storage.private_root(root) / "embedding.json"
    if not path.is_symlink() and not path.exists():
        return sf.DEFAULT_MODEL
    try:
        cfg = project.read(path)
    except (OSError, ValueError):
        raise ValueError("Cannot read .codex-relay/embedding.json. Check the file and JSON.") from None
    if set(cfg) != {"provider", "model"} or cfg["provider"] != "siliconflow":
        raise ValueError("Expected only provider=siliconflow and model in .codex-relay/embedding.json. "
                         "Keep credentials outside the project.")
    return document(cfg["model"])["model"]


def initialize(root):
    path = storage.private_root(root) / "embedding.json"
    if not path.exists() and not path.is_symlink():
        project.save(path, document(sf.DEFAULT_MODEL))


def set_model(root, model):
    if not project.settings(root):
        raise ValueError("Run relay setup in this project first")
    default_model(root)  # Preserve malformed or custom files for manual review.
    project.save(root / CONFIG, document(model))


def last_hook_key(root):
    # Report presence only, never a token, its hash or the associated conversation.
    try:
        event = project.read(storage.private_root(root) / "last-capture.json")
    except (OSError, ValueError):
        return None
    flag = event.get("embedding_key_present")
    return flag if type(flag) is bool else None


def status(root):
    return dict(document(default_model(root)), dimensions=sf.DIM, config=CONFIG,
                key_present=sf.key_present(), last_hook_key_present=last_hook_key(root),
                available_models=list(sf.MODELS))
