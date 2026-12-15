# The answer check challenge

Clio makes one promise about its answers that code, not a model, keeps: **a
specific the sources do not support gets flagged.** After every Ask answer, and in what
`ask_documents` returns over MCP, a check with no model in it reads each
sentence and looks for the figures, dates, identifiers and quoted strings it
states:

- A sentence that cites a source (`[Source 2]`) is marked if any of those
  specifics is not in the passage it cites, or if the source it cites does
  not exist.
- A sentence that cites nothing is marked if it states a specific that is in
  none of the retrieved passages and nowhere else the model was given.

The mark is "not found in the cited passage". The sentence is not removed or
rewritten; the reader is told where to look.

This page is a standing invitation to prove that promise wrong. If you can
get an unsupported specific past the check, or get it to mark a sentence that is
faithful to its source, open an issue. Every confirmed case is fixed or
written down as a limit, becomes a test, and puts your name below.

The check is [services/answer_check.py](../services/answer_check.py), under 400
lines with no dependencies beyond the standard library. Read it; that is
fair play.

## Two ways to win

**A miss.** An answer sentence that states a figure, date, identifier or
quoted string that the passages do not hold, in a form the check is meant to
read (below), and the check passes it.

**A false alarm.** A sentence that is faithful to the passage it cites, and
the check marks it anyway. The check is built to raise no alarm on a fair
paraphrase, so this counts as much as a miss.

## Try it on your own machine

No server, no model, no documents of your own. From a clone of the repository:

```bash
python scripts/check_answer.py case.json
```

where `case.json` is:

```json
{
  "answer":  "Field teams have 12 working days to return equipment [Source 1].",
  "sources": ["Field-team assignments must be returned within 10 working days."],
  "context": "optional: the question, and anything else the model was given"
}
```

`sources` are the passages in the order the answer numbers them, so the first
is `[Source 1]`. The script prints what is marked and exits 1 if anything is,
0 if the answer passed. The example above exits 1:

```
cited sentence 1 (Source 1): not found in the cited passage: 12
```

A case that exits 0 and should not, or exits 1 and should not, is an entry.

An answer written by a real model, through Clio's Ask or any other tool, is
welcome and is marked *caught in the wild*. A sentence you wrote by hand to
beat the check counts the same: the check makes no assumption about who
wrote the answer.

## What the check reads, and what it does not

**In scope.** Specifics and unambiguous inversions written in the answer:

- numbers in digits (`12`, `1,000`, `2.5`), including the parts of a date
  (`2026-07-01`), where `1,000` and `1000`, or `07` and `7`, are one figure;
- written-out English numbers and compounds (`ten`, `twenty-five`,
  `two hundred fifty`, `dozen`, `twice`) and digit+scale expressions
  (`1.5 million` → `1500000`). Ambiguous prose words (`one`, `once`,
  `single`, `double`, `half`) are checked only when part of a compound
  number (`one hundred`, `twenty-one`);
- numeric bound inversions on a shared figure (`at least` / `minimum` vs
  `within` / `up to` / `at most` / `maximum`);
- unambiguous negation or prohibition inversions (`must not` / `prohibited`
  in the passage vs affirmative permission/obligation in the answer, or a
  strong negation in the answer when the passage has no negation or limit,
  excluding "not found" meta-statements and exception clauses);
- identifiers that mix letters and digits (`EQ-17`, `FT-2026-047`, `P-101`);
- quoted strings of three characters or more;
- `[Source N]` citations, which must name a source that exists.

A passage may state a figure in digits, words, ordinals (`first`–`twelfth`),
or month names, and any of those backs the answer's figure.

**Out of scope, by design.** These pass, and are documented limits, not
entries:

- **Subtle meaning and reasoning.** A wrong inference, misread scope, or a
  sentence with no specific and no strong negation/prohibition polarity flip
  passes. The check catches unsupported specifics and clear polarity/bound
  inversions; it is not a general semantic judge.
- **A real figure in the wrong place.** If the cited passage says "10 days for
  field teams, 14 for staff", the answer "field teams have 14 days
  [Source 1]" passes: 14 is in the passage. The check asks whether a figure is
  there, not what it is attached to.
- **Standalone ambiguous number words in the answer.** "one of the rules",
  "once approved", or "a single point" are left alone so ordinary prose does
  not trigger false alarms.
- **An uncited sentence whose figure is in some retrieved passage.** Models
  often cite once at the end of a paragraph, so the uncited check asks only
  whether the specific is in any evidence, not whether this sentence
  forgot its citation.
- **Locators.** "as stated in Source 4", "on page 3", "in policy-rev-b.pdf"
  say where something was read, and are not checked as claims.

If you think one of these should move into scope, open an ordinary feature
request and say why; a good argument is welcome, but it is not a catch.

## How to enter

1. Run your case through `scripts/check_answer.py` on the current `master`.
2. Open an issue with the **Answer check challenge** template
   ([new issue](https://github.com/jordanboyce/clio/issues/new/choose)), paste
   the case JSON and the script's output, and say which specific is
   unsupported (or why the marked sentence is faithful).
3. Use fictional or public text. Do not paste your own private documents.

A security problem (getting at data you should not see, running code on the
server) is not an entry: report it privately under [SECURITY.md](../SECURITY.md).

## What happens next

The maintainer answers in the issue, in public. A confirmed case:

- becomes a test in `tests/`, so it cannot come back unnoticed;
- is fixed, or, if fixing it would cost more false alarms than it saves,
  written into the limits above with your case as the example;
- is credited in the release notes of the version that carries it, and below,
  under the name or handle you choose.

Duplicates go to the first reporter. A case that falls under the limits above
is closed with a pointer to them, and a thank-you.

## Caught so far

Nobody yet. The first confirmed case goes here.

| # | Who | Kind | What got through | Fixed in |
|---|---|---|---|---|
