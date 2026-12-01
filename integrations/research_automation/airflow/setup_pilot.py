"""Write the untracked files the Airflow pilot stack needs, without printing a secret.

    python setup_pilot.py              the pilot: .env and config/ for a real Clio
    python setup_pilot.py --standin    a test stack against the stand-in server (not Clio)

Standard library only. Nothing is overwritten: a file that exists is left as it
is and reported, so running this twice is safe. Secrets are generated here and
written straight to files that git ignores; none is ever echoed.

What it writes for the pilot:

    .env                  Airflow's own secrets (database password, signing keys,
                          the admin password for the UI) and two settings for you
    config/research.toml  a copy of the example, for you to fill in
    config/.env           where you put CLIO_RESEARCH_APP_KEY (left empty here)

It does not register an app in Clio, create a collection or obtain a key. Those
are an administrator's decisions.
"""

from __future__ import annotations

import argparse
import base64
import os
import secrets
import shutil
import stat
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _owner_only_on_windows(path: Path) -> bool:
    """Drop what the file inherits from its folder and leave one entry: the person running this.

    The mode passed to os.open means nothing on Windows, where a new file takes
    its folder's access list, and that commonly lets every local user read it.
    """
    user = os.environ.get("USERNAME") or ""
    domain = os.environ.get("USERDOMAIN") or ""
    if not user:
        return False
    who = f"{domain}\\{user}" if domain else user
    try:
        done = subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"{who}:(R,W,D)"],
                              capture_output=True, text=True)
    except OSError:
        return False
    return done.returncode == 0


def _write_private(path: Path, text: str) -> bool:
    """Create the file for its owner alone. False when it is already there."""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, stat.S_IRUSR | stat.S_IWUSR)
    if os.name == "nt" and not _owner_only_on_windows(path):
        print(f"  ! could not restrict {path} to your account: check its permissions before it holds a secret")
    with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
        out.write(text)
    return True


def _airflow_env(sources: str, ui_port: int, extra: str = "") -> str:
    fernet = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    return (
        "# Written by setup_pilot.py. Untracked. Do not commit, paste or share this file.\n"
        "# Airflow's own secrets. The Clio app key is NOT here: see config/.env.\n"
        f"POSTGRES_PASSWORD={secrets.token_hex(24)}\n"
        f"AIRFLOW_FERNET_KEY={fernet}\n"
        f"AIRFLOW_JWT_SECRET={secrets.token_urlsafe(48)}\n"
        f"AIRFLOW_API_SECRET_KEY={secrets.token_urlsafe(48)}\n"
        "AIRFLOW_ADMIN_USER=admin\n"
        f"AIRFLOW_ADMIN_PASSWORD={secrets.token_urlsafe(18)}\n"
        "\n"
        "# The folder of approved sources on this machine, as a full path. Mounted read-only.\n"
        f"CLIO_RESEARCH_SOURCES={sources}\n"
        "# The UI is published on 127.0.0.1 at this port, and nowhere else.\n"
        f"AIRFLOW_UI_PORT={ui_port}\n"
        f"{extra}"
    )


def _report(made: bool, path: Path, what: str) -> None:
    print(f"  {'wrote' if made else 'kept '}  {path.relative_to(HERE)}  ({what})")


def pilot() -> int:
    print("Pilot stack (a real Clio):")
    # Left empty on purpose: Compose then refuses to start and says which setting is missing.
    made = _write_private(HERE / ".env", _airflow_env("", 8280))
    _report(made, HERE / ".env", "Airflow's secrets; set CLIO_RESEARCH_SOURCES in it")
    config = HERE / "config" / "research.toml"
    made = not config.exists()
    if made:
        config.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(HERE / "research.example.toml", config)
    _report(made, config, "fill in base_url and collection_id")
    made = _write_private(HERE / "config" / ".env", "# The registered app's key, from Clio's Admin, Registered apps.\n"
                                                    "CLIO_RESEARCH_APP_KEY=\n")
    _report(made, HERE / "config" / ".env", "put the app key here; read only when a task runs")
    print("\nNext: edit those three files, then  docker compose build  and  docker compose up -d")
    print("The admin password for the UI is AIRFLOW_ADMIN_PASSWORD in .env.")
    return 0


def standin() -> int:
    """A stack whose "Clio" is the test stand-in. Its key is made up here and opens nothing real."""
    work = HERE / "standin" / "work"
    print("Test stack (the stand-in server, NOT Clio):")
    extra = (
        "\n# Test stack only: short waits so a retry can be watched.\n"
        "CLIO_RESEARCH_STANDIN=1\n"
        "CLIO_RESEARCH_RETRY_DELAY_MINUTES=0.25\n"
        "CLIO_RESEARCH_CONFIG_DIR=./standin/work/config\n"
    )
    env_path = work / "stack.env"
    made = _write_private(env_path, _airflow_env("./standin/work/sources", 8281, extra))
    _report(made, env_path, "Airflow's secrets for the test stack")

    config = work / "config" / "research.toml"
    made = not config.exists()
    if made:
        config.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(HERE / "standin" / "research.toml", config)
    _report(made, config, "points at the stand-in")
    made = _write_private(work / "config" / ".env",
                          f"# A made-up key for the stand-in server. It opens nothing real.\n"
                          f"CLIO_RESEARCH_APP_KEY=clio_app_standin-{secrets.token_hex(16)}\n")
    _report(made, work / "config" / ".env", "the stand-in's made-up key")

    sources = work / "sources"
    made = not sources.exists()
    if made:
        shutil.copytree(HERE / "standin" / "sources", sources)
    _report(made, sources, "a working copy of the sample sources")
    print("\nNext:  docker compose --env-file standin/work/stack.env -f docker-compose.yaml "
          "-f docker-compose.standin.yaml up -d --build")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--standin", action="store_true", help="set up the test stack against the stand-in server")
    args = parser.parse_args()
    return standin() if args.standin else pilot()


if __name__ == "__main__":
    sys.exit(main())
