"""Verify locally built distribution contents before publishing any artifacts."""
import ast
import hashlib
from pathlib import Path, PurePosixPath
import re
import tarfile
import zipfile

root = Path(__file__).resolve().parents[1]
package = root / "codex_relay"
version = ast.literal_eval((package/"__init__.py").read_text().split("__version__ = ")[1].strip())
required = {str(p.relative_to(root).as_posix()) for p in package.glob("*.py")}
required.update({"codex_relay/skills/codex-relay/SKILL.md", "codex_relay/skills/codex-relay/agents/openai.yaml"})
required.update("codex_relay/web/" + name for name in ("index.html", "app.js", "style.css"))
unexpected = re.compile(rb"/[U]sers/[^/\s]{2,}/|[A-Za-z]:\\Users\\|(?:sk-|pk-|ghp_|github_pat_)[A-Za-z0-9_-]{20,}")
base = "codex_relay-" + version
wheel = root / "dist" / (base + "-py3-none-any.whl")
archive = root / "dist" / (base + ".tar.gz")


def check(name, data, source=False):
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or unexpected.search(data):
        raise ValueError("Unexpected path or sensitive content in " + name)
    if name in required:
        if data != (root/name).read_bytes():
            raise ValueError("Stale package file " + name)
        return
    if source and (name.startswith("codex_relay.egg-info/") or name == "PKG-INFO"
                   or name in {"setup.cfg", "pyproject.toml", "MANIFEST.in", "README.md", "README.en.md",
                               "CHANGELOG.md", "install.py", "relay.py", "scripts/check_dist.py",
                               "bench.py", "bench_embeddings.py", "LICENSE"}
                   or re.fullmatch(r"test_\w+\.py", name)):
        return
    if not source and name.startswith(base+".dist-info/"):
        return
    raise ValueError("Unexpected file " + name)


with zipfile.ZipFile(wheel) as dist:
    if required - set(dist.namelist()):
        raise ValueError("Incomplete wheel")
    for name in dist.namelist():
        check(name, dist.read(name))
with tarfile.open(archive, "r:gz") as dist:
    files = set()
    for member in dist:
        if member.isdir():
            continue
        if not member.isfile() or not member.name.startswith(base+"/"):
            raise ValueError("Unsafe source member")
        name = member.name.split("/", 1)[1]
        check(name, dist.extractfile(member).read(), source=True)
        files.add(name)
    if required - files:
        raise ValueError("Incomplete source distribution")
for path in (wheel, archive):
    print(hashlib.sha256(path.read_bytes()).hexdigest(), path.name, sep="  ")
