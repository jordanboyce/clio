"""The code retrieval benchmark (scripts/code_retrieval_bench.py) under pytest.

The fixture check always runs. Against the pinned commit it runs only where
that commit is in the clone (a shallow CI checkout does not have it). The
benchmark itself embeds nine thousand passages per arm and is skipped unless
``CLIO_CODE_RETRIEVAL_BENCH=1`` is set:

    CLIO_CODE_RETRIEVAL_BENCH=1 venv/Scripts/python -m pytest tests/benchmark/test_code_retrieval_bench.py -s
"""

import importlib.util
import os
import pathlib
import sys

import pytest

_SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "code_retrieval_bench.py"
_spec = importlib.util.spec_from_file_location("code_retrieval_bench", _SCRIPT)
bench = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = bench
_spec.loader.exec_module(bench)

RUN_BENCHMARK = os.environ.get("CLIO_CODE_RETRIEVAL_BENCH", "").strip().lower() in ("1", "true", "yes")


def test_the_fixture_is_consistent():
    fixture = bench.load_fixture()
    assert bench.validate_fixture(fixture) == []
    assert set(fixture.repositories) == {"backend", "frontend"}
    assert len(fixture.questions) >= 150
    per_repository = {name: sum(1 for q in fixture.questions if q["repository"] == name)
                      for name in fixture.repositories}
    assert min(per_repository.values()) >= 50, per_repository


def test_every_labelled_file_exists_at_the_pinned_commit():
    fixture = bench.load_fixture()
    if not bench.commit_available(fixture.commit):
        pytest.skip(f"{fixture.tag or fixture.commit[:7]} is not in this clone")
    assert bench.validate_fixture(fixture, bench.tracked_files(fixture.commit)) == []


def test_a_fixture_with_mistakes_is_named_line_by_line():
    fixture = bench.Fixture(
        version=1, commit="0" * 40, tag="", repositories={"backend": ["services"]}, exclude=["__tests__"],
        questions=[
            {"id": "a", "repository": "backend", "category": "where", "question": "Where are tokens made?",
             "files": ["services/mcp_tokens.py"]},
            {"id": "a", "repository": "backend", "category": "nonsense", "question": "What does people.py do?",
             "files": ["services/people.py"]},
            {"id": "b", "repository": "frontend", "category": "how", "question": "How?", "files": ["x.js"]},
            {"id": "c", "repository": "backend", "category": "how", "question": "How is it tested?",
             "files": ["services/__tests__/x.py", "api/admin.py"]},
            {"id": "d", "repository": "backend", "category": "how", "question": " ", "files": []},
        ],
    )
    problems = bench.validate_fixture(fixture, tracked=["services/people.py"])
    text = "\n".join(problems)
    assert "duplicate question ids" in text
    assert "a: unknown category 'nonsense'" in text
    assert "a: the question names its own file" in text
    assert "a: services/mcp_tokens.py does not exist at 0000000" in text
    assert "b: unknown repository 'frontend'" in text
    assert "c: services/__tests__/x.py is not in the backend corpus" in text
    assert "c: api/admin.py is not in the backend corpus" in text
    assert "d: no question" in text and "d: needs one to three files" in text
    assert "no questions in categories" in text


# ── What a file says about itself ───────────────────────────────────────────


@pytest.mark.parametrize("suffix, text, expected", [
    (".py", '"""Who counts as an administrator.\n\nTwo operator lists name them."""\nimport os\n',
     "Who counts as an administrator. Two operator lists name them."),
    (".py", '#!/usr/bin/env python\n# -*- coding: utf-8 -*-\n"""Backs up the data directory, verifies and restores it."""\n',
     "Backs up the data directory, verifies and restores it."),
    (".py", "# Shared limits for every parser that runs in a helper process.\nimport os\n",
     "Shared limits for every parser that runs in a helper process."),
    (".js", "// What an index job says about the files it did not index.\n//\n// Two things.\nexport const a = 1\n",
     "What an index job says about the files it did not index. Two things."),
    (".js", "/**\n * Formats byte counts for people.\n * Used by every size shown.\n */\nexport function f() {}\n",
     "Formats byte counts for people. Used by every size shown."),
    (".vue", "<template>\n  <!-- Who uses this deployment, and what happens to their work. -->\n  <section></section>\n</template>\n",
     "Who uses this deployment, and what happens to their work."),
    (".vue", "<template>\n  <div></div>\n</template>\n\n<script setup>\n// Groups failed files by the reason they share.\nimport { ref } from 'vue'\n</script>\n",
     "Groups failed files by the reason they share."),
])
def test_the_sentence_a_file_opens_with(suffix, text, expected):
    assert bench.leading_description(text, suffix) == expected


@pytest.mark.parametrize("suffix, text", [
    (".py", "import os\n\n\ndef main():\n    \"\"\"Runs the thing that is described here at some length.\"\"\"\n"),
    (".py", "# Copyright 2026 Example Corp. All rights reserved worldwide.\nimport os\n"),
    (".js", "/* eslint-disable no-console, no-unused-vars, vue/no-v-html */\nexport const a = 1\n"),
    (".js", "// TODO\nexport const a = 1\n"),
    # A comment further down a template labels one part of it, not the component.
    (".vue", "<template>\n  <div>\n    <!-- Create a new share link for this collection -->\n  </div>\n</template>\n"),
    (".js", "import { ref } from 'vue'\n\n// Remembers the last collection the person opened here.\nexport const last = ref('')\n"),
])
def test_what_is_not_a_description(suffix, text):
    assert bench.leading_description(text, suffix) == ""


def test_a_long_opening_is_cut_at_a_sentence():
    text = '"""' + "The first sentence says what this module is for. " * 12 + '"""\n'
    said = bench.leading_description(text, ".py")
    assert 80 < len(said) <= 240 and said.endswith(".")


# ── The header under each arm ───────────────────────────────────────────────


def test_the_header_each_arm_embeds():
    about = dict(path="services/people.py", stored_name="services_people.py", language="python",
                 symbol="offboard", description="The people who use this deployment.")
    assert bench.header("2", **about) == "services people"
    assert bench.header("3a", **about) == "services/people.py · python · offboard"
    assert bench.header("3b", **about) == "services/people.py · python · offboard\nThe people who use this deployment."
    # Nothing is invented for a file that says nothing about itself.
    silent = dict(about, description="", symbol=None, language="generic")
    assert bench.header("3b", **silent) == "services/people.py" == bench.header("3a", **silent)


def test_scores_are_counted_over_every_question():
    def outcome(rank, described=True, category="where", repository="backend"):
        return bench.Outcome(question_id=str(rank), repository=repository, category=category,
                             described=described, rank=rank, latency_ms=10.0, top_files=[])

    rows = [outcome(1), outcome(2), outcome(7, described=False), outcome(None, described=False, category="how")]
    said = bench.summarize(rows)
    assert (said["n"], said["recall@1"], said["recall@5"], said["recall@10"]) == (4, 0.25, 0.5, 0.75)
    assert said["mrr"] == round((1 + 0.5 + 1 / 7) / 4, 3)
    groups = bench.breakdown(rows)
    assert groups["file describes itself: no"]["recall@10"] == 0.5
    assert groups["category: how"]["n"] == 1 and groups["repository: backend"]["n"] == 4


@pytest.mark.skipif(not RUN_BENCHMARK, reason="set CLIO_CODE_RETRIEVAL_BENCH=1 to embed the corpus and run it")
def test_the_benchmark_runs_and_reports_every_arm():
    fixture = bench.load_fixture()
    if not bench.commit_available(fixture.commit):
        pytest.skip(f"{fixture.tag or fixture.commit[:7]} is not in this clone")
    report = bench.run_benchmark(fixture, arms=("2", "3b"), reranker=False)
    assert report["failed_files"] == []
    for arm in ("2", "3b"):
        assert report["arms"][arm]["no reranker"]["summary"]["all"]["n"] == len(fixture.questions)
    print(bench.render_markdown(report))
