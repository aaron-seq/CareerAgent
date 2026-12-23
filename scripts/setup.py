"""Create ``.venv`` and install CareerAgent's reviewed dependencies.

``python -m scripts.setup`` installs the app and the development tools;
``--runtime`` installs only what the app needs. Linux x86-64 uses the
hash-checked lock for this Python version. Other platforms have no reviewed
lock, so they resolve the version ranges in the requirements files.
Uses only the standard library, because nothing is installed yet.
"""

from __future__ import annotations

import argparse
import platform
import shutil
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUPPORTED = ((3, 11), (3, 12), (3, 13))
# Fixed Soup Sieve releases exclude 3.11.0-3.11.4 (requirements/locks/README.md).
MINIMUM = (3, 11, 5)


def install_args(
    version: tuple[int, int], system: str, machine: str, runtime: bool
) -> list[str]:
    """The ``pip install`` arguments for one interpreter and platform."""
    if system == "Linux" and machine.lower() in {"x86_64", "amd64"}:
        kind = "runtime" if runtime else "test"
        lock = f"requirements/locks/{kind}-py{version[0]}{version[1]}.txt"
        return ["--require-hashes", "--only-binary=:all:", "-r", lock]
    return ["-r", "requirements.txt" if runtime else "requirements-test.txt"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--runtime", action="store_true", help="skip test, lint and type tools"
    )
    args = parser.parse_args(argv)

    version = (sys.version_info.major, sys.version_info.minor)
    if version not in SUPPORTED or tuple(sys.version_info[:3]) < MINIMUM:
        print(
            "CareerAgent needs Python 3.11.5 or newer, 3.12 or 3.13; this is "
            f"{'.'.join(str(part) for part in sys.version_info[:3])}. Run this "
            "command with a supported one, for example: "
            "python3.12 -m scripts.setup",
            file=sys.stderr,
        )
        return 1

    windows = platform.system() == "Windows"
    env_dir = ROOT / ".venv"
    python = env_dir / ("Scripts/python.exe" if windows else "bin/python")
    if python.exists():
        probe = "import sys; print('%d.%d' % sys.version_info[:2])"
        found = subprocess.run(
            [str(python), "-c", probe], capture_output=True, text=True, check=False
        ).stdout.strip()
        if found != f"{version[0]}.{version[1]}":
            print(
                f".venv uses Python {found or 'that no longer starts'}, not "
                f"{version[0]}.{version[1]}. Remove or rename .venv, then retry.",
                file=sys.stderr,
            )
            return 1
    else:
        print("Creating .venv", flush=True)
        existed = env_dir.exists()
        try:
            venv.create(env_dir, with_pip=True)
        except BaseException:  # Ubuntu's venv exits when python3-venv is missing
            if not existed:  # kept, it would pass for a working one next time
                shutil.rmtree(env_dir, ignore_errors=True)
            raise

    install = install_args(version, platform.system(), platform.machine(), args.runtime)
    print(f"Installing from {install[-1]}", flush=True)
    # Early 3.11 and 3.12 releases bundle a pip that cannot read the locks.
    for arguments in (["pip>=24"], install):
        done = subprocess.run(
            [str(python), "-m", "pip", "install", *arguments], cwd=ROOT, check=False
        )
        if done.returncode:
            print("Installation failed; see the pip output above.", file=sys.stderr)
            return done.returncode

    activate = (
        ".venv\\Scripts\\Activate.ps1" if windows else "source .venv/bin/activate"
    )
    print(f"\nReady. Start the app with:\n\n  {activate}\n  streamlit run app.py\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
