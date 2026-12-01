"""clio-research: the command line.

    clio-research preflight --config research.toml
    clio-research run --config research.toml --dry-run
    clio-research run --config research.toml

The app key is read from CLIO_RESEARCH_APP_KEY, or from an untracked .env
beside the config file. There is no option to pass it: an argument is visible
to every process on the host and is kept in shell history.

Exit codes: 0 the run succeeded, 1 it failed, 2 the configuration is wrong,
3 it is incomplete (some source is not verified), 4 an upload needs reconciling
by a person before anything is sent again.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path
from typing import Optional, Sequence

from clio_research import __version__, redact, stages
from clio_research.client import ClientError
from clio_research.config import Config, ConfigError, load_config, read_app_key
from clio_research.context import Context, StageError

EXIT_OK, EXIT_FAILED, EXIT_CONFIG, EXIT_LOCKED = 0, 1, 2, 5
_LOGGER = logging.getLogger("clio_research")


def _set_up_logging(verbose: bool, secret: Optional[str]) -> None:
    for handler in list(_LOGGER.handlers):
        _LOGGER.removeHandler(handler)
    for old in list(_LOGGER.filters):
        _LOGGER.removeFilter(old)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    _LOGGER.addHandler(handler)
    _LOGGER.setLevel(logging.INFO if verbose else logging.WARNING)
    if secret:
        redact.guard(secret)     # the last line of defence: whatever is logged, the key is not in it


def _fail(message: str) -> None:
    print(message, file=sys.stderr)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clio-research",
        description="Take approved sources from a folder into a Clio collection and prove they can be found.",
    )
    parser.add_argument("--version", action="version", version=f"clio-research {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    def common(command: argparse.ArgumentParser) -> None:
        command.add_argument("--config", required=True, type=Path, help="the TOML config file")
        command.add_argument("--verbose", "-v", action="store_true", help="log each step to stderr")

    run = commands.add_parser("run", help="snapshot the folder, upload what is there, verify it")
    common(run)
    run.add_argument("--dry-run", action="store_true",
                     help="show what would be uploaded; writes nothing and only reads from Clio")
    run.add_argument("--json", action="store_true", help="print the result as JSON")
    run.add_argument("--regenerate", action="store_true",
                     help="run the retrieval checks and draft the briefing afresh even if nothing changed; "
                          "the questions are put to the model again, which may cost again")
    common(commands.add_parser("preflight", help="check the app's access; reads only"))
    common(commands.add_parser("status", help="show what the ledger holds; asks nothing of Clio"))
    resubmit = commands.add_parser(
        "resubmit", help="mark one source to be sent again on the next run. This command checks nothing "
                         "in Clio: look there first that no job for it is still waiting or running")
    common(resubmit)
    resubmit.add_argument("--source", required=True, help="the source id, as a summary shows it (local:path/name.md)")
    abandon = commands.add_parser(
        "abandon", help="give up on a run that was started one stage at a time (by Airflow, say) and will "
                        "never be finished; its unfinished uploads are picked up by the next run")
    common(abandon)
    abandon.add_argument("--run", required=True, help="the run id, as status shows it")
    return parser


def _preflight(config: Config, key: str) -> int:
    ctx = Context(config, stages.make_client(config, key), None, "preflight", time.sleep, time.monotonic)  # type: ignore[arg-type]
    try:
        _, detail = stages.preflight(ctx)
    except (StageError, ClientError) as error:
        _fail(f"preflight failed: {error}")
        return EXIT_FAILED
    print(json.dumps(detail, indent=2, sort_keys=True))
    return EXIT_OK


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parser().parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as error:
        for problem in error.problems:
            _fail(f"config: {problem}")
        return EXIT_CONFIG

    # These two only read or mark the ledger: no key is needed, and none is looked for.
    if args.command == "status":
        print(json.dumps(stages.status(config), indent=2, sort_keys=True))
        return EXIT_OK
    if args.command == "resubmit":
        try:
            print(json.dumps(stages.resubmit(config, args.source), indent=2, sort_keys=True))
        except KeyError:
            _fail(f"the ledger has never seen a source called {args.source}")
            return EXIT_FAILED
        except (stages.LockHeld, stages.RunInProgress) as error:
            _fail(f"not done: {error}")
            return EXIT_LOCKED
        return EXIT_OK

    if args.command == "abandon":
        try:
            run = stages.abandon_run(config, args.run)
        except KeyError:
            _fail(f"the ledger has no run called {args.run}")
            return EXIT_FAILED
        except stages.LockHeld as error:
            _fail(f"not done: {error}")
            return EXIT_LOCKED
        print(json.dumps({"run_id": run["run_id"], "status": run["status"]}, indent=2, sort_keys=True))
        return EXIT_OK

    dry_run = args.command == "run" and args.dry_run
    try:
        key: Optional[str] = read_app_key(config)
    except ConfigError as error:
        if not dry_run:
            _fail(f"config: {error}")
            return EXIT_CONFIG
        key = None
    _set_up_logging(args.verbose, key)

    if args.command == "preflight":
        assert key is not None
        return _preflight(config, key)
    if dry_run:
        planned = stages.plan(config, key)
        print(json.dumps(planned, indent=2, sort_keys=True))
        return EXIT_FAILED if planned["preflight"]["status"] == "failed" else EXIT_OK

    assert key is not None
    try:
        result = stages.run(config, key, regenerate=args.regenerate)
    except (stages.LockHeld, stages.RunInProgress) as error:
        _fail(f"not started: {error}")
        return EXIT_LOCKED
    except stages.StateBelongsElsewhere as error:
        _fail(f"config: {error}")
        return EXIT_CONFIG
    if args.json:
        print(json.dumps({"run_id": result.run_id, "status": result.status,
                          "summary": str(result.summary_path)}, indent=2))
    else:
        print(f"run {result.run_id}: {result.status}")
        print(f"summary: {result.summary_path}")
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
