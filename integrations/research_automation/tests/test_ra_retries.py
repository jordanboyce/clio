"""Trying again, and when not to (FIXTURE evidence).

A read that failed for a passing reason is repeated a bounded number of times.
An upload is repeated only when Clio's answer shows that nothing was made. A
refusal that would only be repeated is not retried at all.
"""

from __future__ import annotations

import pytest

from conftest import KEY, write_config
from test_ra_repeat import OTHER, _by_source
from test_ra_run import _put, _run, _summary


def _client(clio, sleeps, **options):
    from clio_research.client import ClioClient, RetryPolicy

    policy = RetryPolicy(attempts=options.pop("attempts", 4), backoff=0.01,
                         deadline=options.pop("deadline", 5.0), sleep=sleeps.append)
    return ClioClient(clio.base_url, KEY, retry=policy)


def test_a_read_that_fails_in_passing_is_tried_again(clio):
    sleeps: list[float] = []
    clio.fail_next("GET", "/me", 503, "database_busy", times=2)
    assert _client(clio, sleeps).me()["name"] == "fixture-app"
    assert clio.count("GET", "/me") == 3
    assert sleeps == [0.01, 0.02]                         # backing off between tries


def test_a_read_whose_answer_never_arrives_is_tried_again(clio):
    sleeps: list[float] = []
    clio.fail_next("GET", "/me", drop=True)
    assert _client(clio, sleeps).me()["name"] == "fixture-app"
    assert clio.count("GET", "/me") == 2


def test_retries_are_bounded(clio):
    from clio_research.client import ApiError

    sleeps: list[float] = []
    clio.fail_next("GET", "/me", 503, times=10)
    with pytest.raises(ApiError) as gave_up:
        _client(clio, sleeps, attempts=3).me()
    assert gave_up.value.status == 503
    assert clio.count("GET", "/me") == 3


def test_retry_after_is_honoured(clio):
    sleeps: list[float] = []
    clio.fail_next("GET", "/me", 429, "rate_limited", headers={"Retry-After": "2"})
    assert _client(clio, sleeps).me()["name"] == "fixture-app"
    assert sleeps == [2]


def test_a_wait_longer_than_the_deadline_is_not_started(clio):
    from clio_research.client import ApiError

    sleeps: list[float] = []
    clio.fail_next("GET", "/me", 429, "rate_limited", headers={"Retry-After": "3600"})
    with pytest.raises(ApiError) as refused:
        _client(clio, sleeps, deadline=5.0).me()
    assert refused.value.retry_after == 3600
    assert sleeps == [] and clio.count("GET", "/me") == 1


@pytest.mark.parametrize("status, code", [
    (401, "unauthenticated"), (403, "insufficient_scope"), (404, "collection_not_found"),
    (422, "validation_error"), (429, "daily_budget_spent"),
])
def test_an_answer_that_would_only_repeat_is_not_retried(clio, status, code):
    from clio_research.client import ApiError

    sleeps: list[float] = []
    clio.fail_next("GET", "/me", status, code, times=5, headers={"Retry-After": "1"})
    with pytest.raises(ApiError) as refused:
        _client(clio, sleeps).me()
    assert refused.value.code == code
    assert clio.count("GET", "/me") == 1 and sleeps == []


def test_a_scoped_search_is_a_read_and_is_tried_again(clio):
    sleeps: list[float] = []
    document_id = clio.seed("a.md", b"rail fares are repaid")
    clio.fail_next("POST", "/search", 503)
    found = _client(clio, sleeps).search("col-test", "rail fares", document_ids=[document_id])
    assert found["total_results"] == 1 and clio.count("POST", "/search") == 2


def test_an_upload_refused_for_being_over_budget_is_sent_again_because_nothing_was_made(tmp_path, clio):
    _put(tmp_path)
    clio.fail_next("POST", "/documents", 429, "rate_limited", headers={"Retry-After": "0"})
    _, result = _run(tmp_path, clio)

    assert result.status == "succeeded"
    assert clio.count("POST", "/documents") == 2          # the first was refused before any job existed
    assert len(clio.jobs) == 1 and len(clio.uploads) == 1


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_an_upload_answered_with_a_server_error_is_never_sent_again(tmp_path, clio, status):
    _put(tmp_path, "a.md")
    _put(tmp_path, "b.md", OTHER)
    clio.fail_next("POST", "/documents", status)
    _, result = _run(tmp_path, clio)

    assert result.status == "needs_reconciliation"
    assert clio.count("POST", "/documents") == 1
    assert _by_source(_summary(result))["local:a.md"]["state"] == "needs_reconciliation"


def test_a_listing_that_changes_under_the_walk_is_started_again(clio):
    from clio_research.listing import list_all

    for number in range(5):
        clio.seed(f"doc-{number}.md", f"document number {number}".encode())
    client = _client(clio, [])
    client.list_page_size = 2
    clio.bump_on_offset, clio.bump_times = 2, 1           # changes once, while page two is read

    listed = list_all(client, "col-test")

    assert sorted(listed) == [f"doc-{n}.md" for n in range(5)]
    assert clio.count("GET", "/documents") == 2 + 3       # two pages thrown away, then a clean walk of three


def test_a_listing_that_never_holds_still_is_given_up_on(clio):
    from clio_research.listing import ListingChanged, list_all

    for number in range(5):
        clio.seed(f"doc-{number}.md", f"document number {number}".encode())
    client = _client(clio, [])
    client.list_page_size = 2
    clio.bump_on_offset, clio.bump_times = 2, 100

    with pytest.raises(ListingChanged):
        list_all(client, "col-test")
    assert clio.count("GET", "/documents") == 2 * 4       # the first walk and three more, no further


def test_a_run_that_cannot_get_a_steady_listing_sends_nothing(tmp_path, clio):
    path = _put(tmp_path, "a.md")
    _put(tmp_path, "b.md", OTHER)
    _run(tmp_path, clio)
    for number in range(600):                             # more than one page of the whole collection
        clio.seed(f"filler-{number:04}.md", f"filler {number}".encode())
    path.write_bytes(b"edited, and waiting to be sent")
    clio.bump_on_offset, clio.bump_times = 500, 100
    uploads = len(clio.uploads)

    _, result = _run(tmp_path, clio)

    assert result.status == "incomplete"
    assert len(clio.uploads) == uploads
    stage = {s["stage"]: s for s in _summary(result)["stages"]}["ingest_and_wait"]
    assert stage["status"] == "stopped" and "kept changing" in stage["detail"]["message"]
