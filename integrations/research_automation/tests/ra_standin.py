"""Run the stand-in for Clio's /api/v1 as a process of its own. TESTS ONLY.

    python ra_standin.py --host 0.0.0.0 --port 8473

It is the same stand-in the test suite uses in-process (ra_fixture_server.py),
with two extra routes so another process can drive it:

    GET  /__standin/state     counts and names (no document text)
    POST /__standin/control   change how it behaves (see FixtureClio.apply_control)

It is not Clio. It holds everything in memory and forgets it when it stops. A
run against it shows that the client, the ledger and the orchestrator do what
they were written to do, and nothing about a real deployment.

The key it accepts is read the way the integration reads its own: from
CLIO_RESEARCH_APP_KEY, or from that line of a file named with --key-file. So a
test stack exercises the real way a key is supplied. The key is made up for
the test and opens nothing.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(1, str(Path(__file__).resolve().parent.parent))   # the package, when it is not installed

from ra_fixture_server import FixtureClio  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8473)
    parser.add_argument("--collection", default="col-standin")
    parser.add_argument("--key-file", type=Path, help="a .env file holding CLIO_RESEARCH_APP_KEY")
    args = parser.parse_args()

    key = os.environ.get("CLIO_RESEARCH_APP_KEY", "")
    if not key and args.key_file is not None:
        from clio_research.config import _from_env_file

        key = _from_env_file(args.key_file) or ""
    if not key:
        print("no key: set CLIO_RESEARCH_APP_KEY or pass --key-file", file=sys.stderr)
        return 2
    server = FixtureClio(key=key, collection_id=args.collection)
    server.control = True
    server.start(args.host, args.port)
    print(f"stand-in (not Clio) listening on {args.host}:{args.port}, collection {args.collection}", flush=True)

    stop = threading.Event()
    for name in ("SIGTERM", "SIGINT"):
        signal.signal(getattr(signal, name), lambda *_: stop.set())
    while not stop.wait(0.5):
        pass
    server.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
