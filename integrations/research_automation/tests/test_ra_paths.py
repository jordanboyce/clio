"""A state folder deep in the file system (FIXTURE evidence).

Found in phase 6 on Windows against real Clio code: the state folder was 131
characters down, the briefing stage asked the model, and the answer could not be
saved because its temporary file name went past the system's path limit. The
answer was lost and the stage failed with an error nobody could act on.
"""

from __future__ import annotations

import os

import pytest

from conftest import KEY, write_config
from test_ra_briefing import _more, _two_sources
from test_ra_run import _summary

windows_only = pytest.mark.skipif(os.name != "nt", reason="about the path limit of Windows")


def _deep(tmp_path, state_dir_length: int):
    """A folder under tmp_path whose state folder's own path has the given length."""
    padding = state_dir_length - len(str(tmp_path / "x" / "state")) + 1
    if padding < 1:
        pytest.skip("the temporary folder is already deeper than this test needs")
    deep = tmp_path / ("d" * padding)
    deep.mkdir()
    assert len(str(deep / "state")) == state_dir_length
    try:
        probe = deep / ("p" * (300 - len(str(deep)) - 1))
        probe.write_bytes(b"")
        probe.unlink()
    except OSError:
        return deep
    pytest.skip("this system takes long paths, so there is no limit to meet")


def _run(deep, clio):
    from clio_research import stages
    from clio_research.config import load_config

    return stages.run(load_config(write_config(deep, clio.base_url, more=_more())), KEY)


@windows_only
def test_a_state_folder_as_deep_as_the_one_that_failed_now_ends_with_a_briefing(tmp_path, clio):
    deep = _deep(tmp_path, 131)
    _two_sources(deep)

    result = _run(deep, clio)

    assert result.status == "succeeded"
    assert _summary(result)["briefing"]["status"] == "complete"


@windows_only
def test_a_state_folder_too_deep_for_a_run_is_refused_before_anything_is_sent(tmp_path, clio):
    deep = _deep(tmp_path, 150)
    _two_sources(deep)

    result = _run(deep, clio)

    assert result.status == "failed"
    first = _summary(result)["stages"][0]
    assert first["stage"] == "preflight" and first["status"] == "failed"
    assert "state.dir" in first["detail"]["message"] and "150" in first["detail"]["message"]
    assert not first["detail"].get("retryable")
    # Nothing was uploaded and no answer was paid for.
    assert clio.uploads == [] and clio.ask_bodies == [] and clio.billed == 0
    # The probe left nothing behind in the run's folder.
    assert sorted(p.name for p in result.summary_path.parent.iterdir()) == ["summary.json", "summary.md"]


def test_an_answer_that_cannot_be_saved_fails_the_stage_and_says_so(tmp_path, clio, monkeypatch):
    from clio_research import briefing

    real = briefing.write_json_atomic

    def full_disk(path, payload):
        if path.parent.name == "answers":
            raise OSError(28, "No space left on device")
        return real(path, payload)

    monkeypatch.setattr(briefing, "write_json_atomic", full_disk)
    _two_sources(tmp_path)

    result = _run(tmp_path, clio)

    assert result.status == "failed"
    last = _summary(result)["stages"][-1]
    assert last["stage"] == "draft_briefing" and last["status"] == "failed"
    assert "could not be saved" in last["detail"]["message"] and "unexpected" not in last["detail"]["message"]
    assert clio.billed == 1                              # one answer was paid for, and no more were asked
