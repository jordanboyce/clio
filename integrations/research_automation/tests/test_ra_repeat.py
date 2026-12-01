"""Running again (FIXTURE evidence): nothing changed, one file changed, a file gone,
a document gone, the same bytes twice, and a failure that would only fail again."""

from __future__ import annotations

import hashlib

import pytest

from conftest import KEY, write_config
from test_ra_run import DOC, _put, _run, _summary

OTHER = b"# Expenses\n\nMeals on a working journey are repaid up to forty euros a day.\n"
EDITED = b"# Travel policy\n\nThe rail fare ceiling is now one hundred and twenty euros.\n"


def _by_source(summary):
    return {s["source_id"]: s for s in summary["sources"]}


def _record(config, source_id):
    from clio_research.ledger import Ledger

    ledger = Ledger(config.ledger_path)
    try:
        return ledger.source_record(source_id)
    finally:
        ledger.close()


def _resubmit(config, source_id):
    from clio_research import stages

    return stages.resubmit(config, source_id)


def test_a_second_run_with_nothing_changed_sends_nothing_new(tmp_path, clio):
    _put(tmp_path, "a.md")
    _put(tmp_path, "b.md", OTHER)
    _, first = _run(tmp_path, clio)
    assert first.status == "succeeded"
    posts, uploads = clio.count("POST"), len(clio.uploads)

    _, second = _run(tmp_path, clio)

    assert second.status == "no_change" and second.exit_code == 0
    assert clio.count("POST") == posts                    # no upload, no search, no model call
    assert len(clio.uploads) == uploads == 2
    summary = _summary(second)
    assert summary["counts"] == {"current": 2}
    assert all(s["document_id"] for s in summary["sources"])
    assert second.run_id != first.run_id
    assert summary["snapshot_id"] == _summary(first)["snapshot_id"]


def test_an_edited_file_replaces_only_its_own_document(tmp_path, clio):
    path = _put(tmp_path, "a.md")
    _put(tmp_path, "b.md", OTHER)
    _run(tmp_path, clio)
    first_name = clio.uploads[0]["filename"]

    path.write_bytes(EDITED)
    config, third = _run(tmp_path, clio)

    assert third.status == "succeeded"
    assert len(clio.uploads) == 3
    assert clio.uploads[2] == {"filename": first_name, "data": EDITED}   # same name, so Clio replaces it
    sources = _by_source(_summary(third))
    assert sources["local:a.md"]["state"] == "verified"
    assert sources["local:a.md"]["document_id"] == hashlib.sha256(EDITED).hexdigest()[:16]
    assert sources["local:b.md"]["state"] == "current"
    assert len(clio.documents) == 2
    assert _record(config, "local:a.md")["current_sha256"] == hashlib.sha256(EDITED).hexdigest()


def test_a_source_is_current_only_once_its_new_content_is_verified(tmp_path, clio):
    path = _put(tmp_path, "a.md")
    _run(tmp_path, clio)
    name = clio.uploads[0]["filename"]

    path.write_bytes(EDITED)
    clio.behaviour[name] = "not_searchable"
    config, second = _run(tmp_path, clio)

    assert second.status == "incomplete"
    assert _by_source(_summary(second))["local:a.md"]["state"] == "not_retrievable"
    # Uploaded and indexed, but the ledger still names the version that was proven.
    assert _record(config, "local:a.md")["current_sha256"] == hashlib.sha256(DOC).hexdigest()

    clio.documents[name]["searchable"] = True
    _, third = _run(tmp_path, clio)

    assert third.status == "succeeded"
    assert len(clio.uploads) == 2                         # verified again, not uploaded again
    assert _record(config, "local:a.md")["current_sha256"] == hashlib.sha256(EDITED).hexdigest()


def test_a_failure_that_would_only_repeat_is_carried_not_resent(tmp_path, clio):
    _put(tmp_path, "good.md")
    damaged = _put(tmp_path, "damaged.md", b"the fixture cannot read this")
    clio.behaviour["damaged"] = "fail_file"
    _, first = _run(tmp_path, clio)
    assert first.status == "incomplete" and len(clio.uploads) == 2

    _, second = _run(tmp_path, clio)

    assert second.status == "incomplete"                  # still visible, still not a success
    assert len(clio.uploads) == 2
    carried = _by_source(_summary(second))["local:damaged.md"]
    assert carried["state"] == "failed"
    assert carried["detail"]["carried_from_run"] == first.run_id
    assert carried["detail"]["reason"].startswith("The file could not be read")

    # New bytes are a new attempt.
    damaged.write_bytes(b"saved again, and readable now")
    clio.behaviour["damaged"] = "index"
    _, third = _run(tmp_path, clio)
    assert third.status == "succeeded" and len(clio.uploads) == 3


def test_a_file_that_disappears_is_reported_and_nothing_is_deleted(tmp_path, clio):
    _put(tmp_path, "a.md")
    gone = _put(tmp_path, "b.md", OTHER)
    _run(tmp_path, clio)

    gone.unlink()
    _, second = _run(tmp_path, clio)

    assert second.status == "no_change"
    summary = _summary(second)
    assert [s["source_id"] for s in summary["sources"]] == ["local:a.md"]
    (missing,) = summary["missing_from_input"]
    assert missing["source_id"] == "local:b.md"
    assert missing["document_id"] == hashlib.sha256(OTHER).hexdigest()[:16]
    assert clio.count("DELETE") == 0 and len(clio.documents) == 2


def test_a_document_removed_in_clio_is_reported_as_drift_and_not_put_back_unasked(tmp_path, clio):
    _put(tmp_path, "a.md")
    _run(tmp_path, clio)
    name = clio.uploads[0]["filename"]

    del clio.documents[name]
    clio.corpus += 1
    config, second = _run(tmp_path, clio)

    assert second.status == "needs_reconciliation" and second.exit_code == 4
    assert _by_source(_summary(second))["local:a.md"]["state"] == "drifted"
    assert len(clio.uploads) == 1

    # A person decides to send it again.
    assert _resubmit(config, "local:a.md")["resubmit"] is True
    _, third = _run(tmp_path, clio)
    assert third.status == "succeeded" and len(clio.uploads) == 2
    _, fourth = _run(tmp_path, clio)
    assert fourth.status == "no_change" and len(clio.uploads) == 2      # asked once, sent once


def test_the_same_bytes_at_two_paths_are_uploaded_once(tmp_path, clio):
    _put(tmp_path, "a.md")
    _put(tmp_path, "copies/a-again.md")
    _, first = _run(tmp_path, clio)

    assert first.status == "succeeded"
    assert len(clio.uploads) == 1
    sources = _by_source(_summary(first))
    assert sources["local:a.md"]["state"] == "verified"
    duplicate = sources["local:copies/a-again.md"]
    assert duplicate["state"] == "duplicate_of"
    assert duplicate["detail"]["primary"] == "local:a.md"
    assert duplicate["document_id"] == sources["local:a.md"]["document_id"]

    _, second = _run(tmp_path, clio)
    assert second.status == "no_change" and len(clio.uploads) == 1


def test_a_duplicate_does_not_count_as_done_when_its_original_is_not(tmp_path, clio):
    _put(tmp_path, "a.md")
    _put(tmp_path, "copies/a-again.md")
    clio.behaviour[""] = "absent"
    _, result = _run(tmp_path, clio)
    assert result.status == "incomplete"


def test_resubmitting_a_source_the_ledger_has_never_seen_is_refused(tmp_path, clio):
    _put(tmp_path, "a.md")
    config, _ = _run(tmp_path, clio)
    with pytest.raises(KeyError):
        _resubmit(config, "local:no-such-file.md")
