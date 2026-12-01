"""One run at a time on a host, and what a killed process leaves behind (FIXTURE evidence).

These tests use real second processes: one that holds the lock, and one that is
the command line itself, killed while it waits for a job.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from conftest import KEY, PACKAGE_ROOT, write_config
from test_ra_run import _put, _run, _summary

HOLD = (
    "import sys, time; sys.path.insert(0, sys.argv[1]);"
    "from clio_research.lock import RunLock;"
    "lock = RunLock(sys.argv[2]); lock.acquire(); print('held', flush=True); time.sleep(120)"
)


@pytest.fixture()
def holder(tmp_path):
    """Another process holding the run lock of this test's state folder."""
    (tmp_path / "state").mkdir(exist_ok=True)
    process = subprocess.Popen([sys.executable, "-c", HOLD, str(PACKAGE_ROOT), str(tmp_path / "state" / "run.lock")],
                               stdout=subprocess.PIPE, text=True)
    assert process.stdout.readline().strip() == "held"
    yield process
    process.kill()
    process.wait(timeout=10)


def test_a_second_run_is_refused_while_another_holds_the_lock(tmp_path, clio, holder):
    from clio_research.lock import LockHeld

    _put(tmp_path)
    with pytest.raises(LockHeld):
        _run(tmp_path, clio)
    assert clio.requests == []                            # refused before anything was asked of Clio


def test_the_command_line_exits_5_when_locked(tmp_path, clio, holder, monkeypatch, capsys):
    from clio_research import cli

    monkeypatch.setenv("CLIO_RESEARCH_APP_KEY", KEY)
    _put(tmp_path)
    code = cli.main(["run", "--config", str(write_config(tmp_path, clio.base_url))])
    assert code == 5
    assert "another run" in capsys.readouterr().err
    assert clio.requests == []


def test_a_lock_is_not_broken_for_looking_old(tmp_path, clio, holder):
    from clio_research.lock import LockHeld

    lock_file = tmp_path / "state" / "run.lock"
    long_ago = time.time() - 30 * 24 * 3600
    for path in lock_file.parent.glob("run.lock*"):
        try:
            os.utime(path, (long_ago, long_ago))          # a month old, and still held
        except OSError:
            pass                                          # Windows may refuse to touch a locked file; age is moot then
    _put(tmp_path)
    with pytest.raises(LockHeld):
        _run(tmp_path, clio)


def test_a_killed_holders_lock_is_free_at_once(tmp_path, clio, holder):
    _put(tmp_path)
    holder.kill()
    holder.wait(timeout=10)
    _, result = _run(tmp_path, clio)
    assert result.status == "succeeded"


def test_a_person_cannot_ask_for_a_resend_in_the_middle_of_a_run(tmp_path, clio):
    from clio_research import stages
    from clio_research.config import load_config
    from clio_research.lock import LockHeld, RunLock

    _put(tmp_path)
    _run(tmp_path, clio)
    config = load_config(write_config(tmp_path, clio.base_url))
    with RunLock(config.state_dir / "run.lock"):
        with pytest.raises(LockHeld):
            stages.resubmit(config, "local:policy.md")
    assert stages.resubmit(config, "local:policy.md")["resubmit"] is True


def test_the_command_line_killed_while_waiting_is_resumed_by_the_next_run(tmp_path, clio):
    """The whole thing for real: a separate process, killed outright, then a new run."""
    _put(tmp_path)
    config_path = write_config(tmp_path, clio.base_url, limits="job_deadline_seconds = 60")
    clio.pending_polls = 10**9                            # the job stays pending for as long as it is asked about
    process = subprocess.Popen(
        [sys.executable, "-m", "clio_research", "run", "--config", str(config_path)],
        cwd=PACKAGE_ROOT, env={**os.environ, "CLIO_RESEARCH_APP_KEY": KEY},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 30
        while clio.count("GET", "/jobs/1") < 2:           # it has its job id and is polling
            assert time.monotonic() < deadline and process.poll() is None, "the run never reached polling"
            time.sleep(0.05)
    finally:
        process.kill()                                    # no chance to tidy up
        process.wait(timeout=10)
    assert clio.count("POST", "/documents") == 1

    clio.pending_polls = 0
    _, second = _run(tmp_path, clio)                      # the lock died with the process

    assert second.status == "succeeded"
    assert clio.count("POST", "/documents") == 1          # the job was picked up, not replaced
    source = _summary(second)["sources"][0]
    assert source["state"] == "verified" and source["job_id"] == 1
