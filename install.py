"""Install or upgrade the CLI in a private environment and enable one named project."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import venv


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--portable", action="store_true", help="Install the encrypted archive extra")
    parser.add_argument("--wheel", type=Path, help="Use a local wheel and dependencies next to it")
    parser.add_argument("--prefix", type=Path, default=Path.home()/".local")
    args = parser.parse_args()
    root = args.project.resolve(strict=True)
    if not root.is_dir():
        parser.error("Provide a project directory")
    prefix = args.prefix.expanduser().resolve()
    home = prefix/"share"/"codex-relay"/"venv"
    scripts = home/("Scripts" if os.name == "nt" else "bin")
    python = scripts/("python.exe" if os.name == "nt" else "python")
    relay = scripts/("relay.exe" if os.name == "nt" else "relay")
    launch = prefix/"bin"/("relay.cmd" if os.name == "nt" else "relay")
    wrapper = '@echo off\n"'+str(relay)+'" %*\n'
    if launch.is_symlink() or launch.exists():
        own = (os.name != "nt" and launch.is_symlink() and launch.resolve() == relay.resolve()
               or os.name == "nt" and not launch.is_symlink() and launch.read_text() == wrapper)
        if not own:
            parser.error("Another launcher exists. Select a different --prefix.")
    if not python.is_file():
        venv.create(home, with_pip=True)
    command = [str(python), "-m", "pip", "--disable-pip-version-check", "install", "--upgrade"]
    source = str(Path(__file__).resolve().parent)
    if args.wheel:
        wheel = args.wheel.resolve(strict=True)
        if not wheel.name.startswith("codex_relay-") or wheel.suffix != ".whl":
            parser.error("Expected a Codex Relay wheel")
        command += ["--no-index", "--find-links", str(wheel.parent)]
        source = str(wheel)
    subprocess.run(command+[source+("[portable]" if args.portable else "")], check=True)
    launch.parent.mkdir(parents=True, exist_ok=True)
    if not launch.exists():
        if os.name == "nt":
            with launch.open("x") as out:
                out.write(wrapper)
        else:
            launch.symlink_to(relay)
    subprocess.run([str(relay if os.name == "nt" else launch), "--project", str(root), "setup"], check=True)
    print(f"Launcher {launch}. Add its directory to PATH if needed. Verify the four project hooks in Codex.")


if __name__ == "__main__":
    main()
