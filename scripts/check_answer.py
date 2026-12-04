#!/usr/bin/env python
"""Run Clio's answer check on an answer and its passages, with no server and
no model (docs/CHALLENGE.md, the answer check challenge).

    python scripts/check_answer.py case.json
    python scripts/check_answer.py --answer answer.txt --source s1.txt --source s2.txt
    python scripts/check_answer.py case.json --json

A case file is JSON:

    {
      "answer":  "Contractors return equipment within 14 days [Source 1].",
      "sources": ["Contractors return equipment within 7 calendar days."],
      "context": "optional: the question, and anything else the model was given"
    }

``sources`` are the passages in the order the answer numbers them: the first is
[Source 1]. ``context`` matters only to sentences that cite nothing; a figure
found there is not reported as unsupported.

It runs the same two functions Ask runs after every answer
(services/answer_check.py): ``check_answer`` for sentences that cite a source,
and ``uncited_claims`` for sentences that cite none. It prints what each marks
and exits 1 if anything was marked, 0 if the answer passed, 2 on bad input.

Standard library only; it imports nothing from Clio but the check itself.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from services.answer_check import check_answer, uncited_claims  # noqa: E402


def _read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def load_case(args: argparse.Namespace) -> dict:
    if args.case:
        case = json.loads(_read(args.case))
        if not isinstance(case, dict) or not isinstance(case.get("answer"), str):
            raise ValueError("a case file is a JSON object with an \"answer\" string")
        sources = case.get("sources") or []
        if not isinstance(sources, list) or not all(isinstance(s, str) for s in sources):
            raise ValueError("\"sources\" is a list of passage strings, [Source 1] first")
        return {"answer": case["answer"], "sources": sources, "context": str(case.get("context") or "")}
    if not args.answer:
        raise ValueError("give a case file, or --answer with one --source per passage")
    return {
        "answer": _read(args.answer),
        "sources": [_read(p) for p in args.source or []],
        "context": _read(args.context) if args.context else "",
    }


def run(case: dict) -> dict:
    passages = [{"text_snippet": text} for text in case["sources"]]
    return {
        "answer_checks": check_answer(case["answer"], passages),
        "uncited_claims": uncited_claims(case["answer"], passages, case["context"]),
    }


def _report(result: dict) -> str:
    lines: List[str] = []
    seen = set()
    for item in result["answer_checks"]:
        key = (item["sentence"], tuple(item["missing"]))
        if key in seen:  # one line per sentence, not per citation in it
            continue
        seen.add(key)
        cited = ", ".join(f"Source {n}" for n in item["sources"])
        why = "cites a source that does not exist" if item["reason"] == "no_such_source" else "not found in the cited passage"
        lines.append(f"cited sentence {item['sentence'] + 1} ({cited}): {why}: {', '.join(item['missing'])}")
    for item in result["uncited_claims"]:
        lines.append(f"uncited sentence: in no passage: {', '.join(item['missing'])}\n    {item['sentence']}")
    return "\n".join(lines) if lines else "Passed: nothing marked."


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("case", nargs="?", help="a JSON case file (answer, sources, context)")
    parser.add_argument("--answer", help="a text file holding the answer")
    parser.add_argument("--source", action="append", help="a text file holding one passage; repeat, [Source 1] first")
    parser.add_argument("--context", help="a text file holding the question and anything else the model was given")
    parser.add_argument("--json", action="store_true", help="print the raw result as JSON")
    args = parser.parse_args(argv)
    try:
        case = load_case(args)
    except (OSError, ValueError) as exc:
        print(f"check_answer: {exc}", file=sys.stderr)
        return 2
    result = run(case)
    print(json.dumps(result, indent=2, ensure_ascii=False) if args.json else _report(result))
    return 1 if result["answer_checks"] or result["uncited_claims"] else 0


if __name__ == "__main__":
    sys.exit(main())
