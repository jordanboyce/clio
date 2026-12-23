"""Check an Ask answer against the passages it cites (C4).

The Library checks quotes with deterministic code; Ask used to leave its
citations to the system prompt. This runs after every answer (a cached one
too) and needs no model: for each sentence that cites a source, the source
number must exist, and the figures, dates, identifiers and quoted strings in
the sentence must appear in the passages that sentence cites, after the same
normalising the Library uses (services/research/grounding.py). A sentence
that fails is marked "not found in the cited passage"; it is not removed or
rewritten.

What it does not check: wording, meaning or inference. A sentence with no
figures, identifiers or quotes passes as long as its source exists. That is
deliberate; the point is to catch the confident wrong number, the invented
form id, the misquote, with no false alarms on a fair paraphrase.

The citation groups are found with the same pattern the frontend uses
(frontend/src/utils/answerEvidence.js CITATION_GROUP), so the n-th group here
is the n-th citation control on the page.
"""

from __future__ import annotations

import re
from typing import Dict, List, Sequence, Set, Tuple

from services.research.draft_check import sentences
from services.research.grounding import normalize

# Mirrors CITATION_GROUP in frontend/src/utils/answerEvidence.js.
CITATION_GROUP = re.compile(r"\[Source\s+\d+(?:\s*[,;:](?:\s*Source)?[^\]]*)?\]", re.IGNORECASE)
_SOURCE_NUMBER = re.compile(r"Source\s+(\d+)", re.IGNORECASE)

_NUMBER = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)*(?![\w])")
_IDENTIFIER = re.compile(r"\b(?=[A-Za-z0-9_-]*[A-Za-z])(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*\b")
_QUOTED = re.compile(r"[\"“]([^\"“”\n]{3,200})[\"”]")
_LIST_MARKER = re.compile(r"^\s*(?:[#>*-]+\s*)?\d+[.)]\s+")
# The splitter reads "1." at the start of a list item as a sentence of its own.
_BARE_LIST_NUMBER = re.compile(r"^\s*(?:[#>*-]+\s*)?\d+[.)]\s*$")
_LOCATORS = re.compile(
    r"\b(?:sources?|pages?|pp?\.|sections?|revision|rev\.?)\s+[A-Za-z]?\d+[A-Za-z]?\b"
    r"|\S+\.(?:pdf|docx?|xlsx?|csv|md|txt|pptx?|html?|json)\b",
    re.IGNORECASE,
)

_WORD_NUMBERS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
    "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
    "thousand": 1000, "million": 1_000_000, "billion": 1_000_000_000,
    "once": 1, "twice": 2, "single": 1, "double": 2, "half": 0.5, "dozen": 12,
}
_PASSAGE_ORDINALS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6,
    "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10, "eleventh": 11, "twelfth": 12,
}
_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_SCALES = {"hundred": 100, "thousand": 1000, "million": 1_000_000, "billion": 1_000_000_000}
_SPECIAL_WORDS = {"once": 1, "twice": 2, "single": 1, "double": 2, "half": 0.5, "dozen": 12}
# Words that are frequently non-numeric in English prose ("one of the rules",
# "once approved", "a single point") so we only extract them from answers when
# they participate in a compound number ("one hundred", "twenty-one").
_AMBIGUOUS_ANSWER_WORDS = {"one", "once", "single", "double", "half"}
_DIGIT_SCALE = re.compile(
    r"(?<![\w.])(\d+(?:,\d{3})*(?:\.\d+)?)\s+(hundred|thousand|million|billion)\b",
    re.IGNORECASE,
)

# Deterministic negation and numeric-bound mismatch patterns for cited sentences.
_META_NOT_FOUND = re.compile(
    r"\b(?:does\s+not|do\s+not|did\s+not|doesn't|don't|didn't|is\s+not|are\s+not|not)\s+"
    r"(?:mention|state|specify|say|indicate|cover|address|contain|provide|include|found|listed|documented)\b"
    r"|\bno\s+(?:mention|information|details?|evidence|record|data)\b",
    re.IGNORECASE,
)
_STRONG_NEGATION = re.compile(
    r"\b(?:"
    r"must\s+not|mustn't|may\s+not|cannot|can't|never|"
    r"(?:(?:is|are|was|were)\s+)?not\s+(?:allowed|permitted|authorized|approved|required|eligible|covered|applicable|supported|valid|possible)|"
    r"prohibited|forbidden|disallowed|banned|exempt|excluded|"
    r"no\s+longer|does\s+not|do\s+not|did\s+not|doesn't|don't|didn't|is\s+not|are\s+not|isn't|aren't|was\s+not|were\s+not"
    r")\b",
    re.IGNORECASE,
)
_PASSAGE_ANY_NEGATION_OR_LIMIT = re.compile(
    r"\b(?:"
    r"not|no|none|nor|neither|never|cannot|can't|won't|wouldn't|shouldn't|mustn't|"
    r"don't|doesn't|didn't|isn't|aren't|wasn't|weren't|haven't|hasn't|hadn't|"
    r"prohibited|forbidden|disallowed|banned|refused|denied|rejected|revoked|"
    r"exempt|excluded|without|unless|except|only|forbid|forbids|prohibit|prohibits|unable|fails?"
    r")\b",
    re.IGNORECASE,
)
_PASSAGE_STRONG_PROHIBITION = re.compile(
    r"\b(?:must\s+not|mustn't|may\s+not|never|prohibited|forbidden|disallowed|banned|"
    r"not\s+(?:allowed|permitted|authorized|approved))\b",
    re.IGNORECASE,
)
_PASSAGE_EXCEPTION_CUE = re.compile(r"\b(?:unless|except|however|waiver|override)\b", re.IGNORECASE)
_AFFIRMATIVE_PERMISSION_OR_OBLIGATION = re.compile(
    r"\b(?:allowed|permitted|authorized|approved|eligible|always|required|mandatory)\b",
    re.IGNORECASE,
)
_LOWER_BOUND = re.compile(
    r"\b(?:at\s+least|minimum\s+of|minimum|no\s+fewer\s+than|no\s+less\s+than)\b",
    re.IGNORECASE,
)
_UPPER_BOUND = re.compile(
    r"\b(?:within|up\s+to|at\s+most|no\s+more\s+than|maximum\s+of|maximum)\b",
    re.IGNORECASE,
)

_MONTHS = {m: i for i, m in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
     "november", "december"), start=1)}
_MONTHS.update({m[:3]: i for m, i in list(_MONTHS.items())})


def _canonical(number: str) -> str:
    """"1,000" and "1000", "07" and "7", "2.50" and "2.5" are one figure."""
    raw = number.replace(",", "")
    try:
        value = float(raw)
    except ValueError:
        return raw
    return str(int(value)) if value.is_integer() else repr(value)


def _expand_digit_scales(norm: str) -> Tuple[str, List[str]]:
    """Expand '1.5 million' -> '1500000' and return (text_without_scales, expanded_values)."""
    expanded: List[str] = []

    def _replace(match: re.Match) -> str:
        raw_num = match.group(1).replace(",", "")
        scale_word = match.group(2).lower()
        try:
            val = float(raw_num) * _SCALES[scale_word]
        except (ValueError, KeyError):
            return match.group(0)
        expanded.append(_canonical(repr(val)))
        return " "

    cleaned = _DIGIT_SCALE.sub(_replace, norm)
    return cleaned, expanded


def _word_number_values(norm: str, *, include_ambiguous: bool) -> List[str]:
    """Parse written-out English numbers (including compounds like 'twenty-five'
    or 'two hundred fifty') and digit+scale expressions ('1.5 million') into
    canonical numeric strings."""
    cleaned, scaled = _expand_digit_scales(norm)
    found: List[str] = list(scaled)
    tokens = re.findall(r"[a-z0-9]+|[^a-z0-9\s]+", cleaned)
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok in _SPECIAL_WORDS:
            if include_ambiguous or tok not in _AMBIGUOUS_ANSWER_WORDS:
                found.append(_canonical(str(_SPECIAL_WORDS[tok])))
            i += 1
            continue
        if tok not in _UNITS and tok not in _TENS and tok not in _SCALES:
            i += 1
            continue

        # Consume a contiguous number-word sequence (allowing '-' or 'and' inside compounds).
        seq: List[str] = []
        j = i
        while j < n:
            t = tokens[j]
            if t in _UNITS or t in _TENS or t in _SCALES:
                seq.append(t)
                j += 1
            elif t == "-" and seq and j + 1 < n and (tokens[j + 1] in _UNITS or tokens[j + 1] in _TENS or tokens[j + 1] in _SCALES):
                j += 1
            elif t == "and" and seq and seq[-1] in _SCALES and j + 1 < n and (tokens[j + 1] in _UNITS or tokens[j + 1] in _TENS):
                j += 1
            else:
                break

        if len(seq) == 1 and not include_ambiguous and seq[0] in _AMBIGUOUS_ANSWER_WORDS:
            i = j
            continue

        # Evaluate the sequence deterministically (e.g. ["two", "hundred", "fifty"] -> 250).
        total = 0
        current = 0
        for w in seq:
            if w in _UNITS:
                current += _UNITS[w]
            elif w in _TENS:
                current += _TENS[w]
            elif w == "hundred":
                current = (current or 1) * 100
            elif w in _SCALES:
                total += (current or 1) * _SCALES[w]
                current = 0
        value = total + current
        found.append(_canonical(str(value)))
        if include_ambiguous and len(seq) > 1:
            # Also retain component values in passages so partial restatements match.
            for w in seq:
                if w in _WORD_NUMBERS:
                    found.append(_canonical(str(_WORD_NUMBERS[w])))
        i = j
    return found


def _figures_in_passage(text: str) -> Set[str]:
    norm = normalize(text)
    found = {_canonical(n) for n in _NUMBER.findall(norm)}
    found.update(_word_number_values(norm, include_ambiguous=True))
    words = re.findall(r"[a-z]+", norm)
    found.update(str(_PASSAGE_ORDINALS[w]) for w in words if w in _PASSAGE_ORDINALS)
    found.update(str(_MONTHS[w]) for w in words if w in _MONTHS)
    return found


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", normalize(text))


def _claims(sentence: str) -> Tuple[List[str], List[str], List[str]]:
    """The figures, identifiers and quoted strings a sentence states, with
    its citations and any list numbering taken out first."""
    bare = _LIST_MARKER.sub("", CITATION_GROUP.sub(" ", sentence))
    # Where the sentence says where it read it ("as stated in Source 4",
    # "on page 3", "in policy-rev-b.pdf") is not a claim about the passage.
    bare = _LOCATORS.sub(" ", bare)
    quotes = [q.strip() for q in _QUOTED.findall(bare) if len(q.strip()) >= 3]
    unquoted = _QUOTED.sub(" ", bare)
    identifiers = list(dict.fromkeys(m for m in _IDENTIFIER.findall(unquoted) if not m.isdigit()))
    without_ids = _IDENTIFIER.sub(" ", unquoted)
    norm_without_ids = normalize(without_ids)
    without_scales, scaled_figures = _expand_digit_scales(norm_without_ids)
    digit_figures = [_canonical(n) for n in _NUMBER.findall(without_scales)]
    word_figures = _word_number_values(without_scales, include_ambiguous=False)
    figures = list(dict.fromkeys([*scaled_figures, *digit_figures, *word_figures]))
    return figures, identifiers, quotes


def _semantic_mismatches(sentence: str, passages: str, sentence_figures: Sequence[str] = ()) -> List[str]:
    """Detect unambiguous negation/prohibition inversions and numeric bound
    inversions ('at least' vs 'within'/'up to') between a cited sentence and its
    cited passage(s). Conservative by design so fair paraphrases, exceptions,
    and 'not found' meta-statements never alarm."""
    bare = _LIST_MARKER.sub("", CITATION_GROUP.sub(" ", sentence)).strip()
    if not bare or not passages.strip() or _META_NOT_FOUND.search(bare):
        return []
    mismatches: List[str] = []
    # 1. Introduced negation: answer asserts a strong negation/prohibition, but
    # the cited passage contains no negation, prohibition, or restrictive cue.
    sent_neg = _STRONG_NEGATION.search(bare)
    if sent_neg and not _PASSAGE_ANY_NEGATION_OR_LIMIT.search(passages):
        mismatches.append(sent_neg.group(0).strip().lower())
    # 2. Dropped prohibition: passage states an unconditional prohibition while
    # the answer asserts affirmative permission/obligation with no negation.
    elif (
        not _PASSAGE_ANY_NEGATION_OR_LIMIT.search(bare)
        and not _PASSAGE_EXCEPTION_CUE.search(passages)
    ):
        passage_prohib = _PASSAGE_STRONG_PROHIBITION.search(passages)
        sent_affirm = _AFFIRMATIVE_PERMISSION_OR_OBLIGATION.search(bare)
        if passage_prohib and sent_affirm:
            mismatches.append(f"{sent_affirm.group(0).lower()} (passage: {passage_prohib.group(0).lower()})")
    # 3. Numeric bound inversion ('at least' vs 'within'/'up to') when the
    # sentence states a figure that appears in the passage.
    if sentence_figures:
        s_lower = _LOWER_BOUND.search(bare)
        s_upper = _UPPER_BOUND.search(bare)
        p_lower = _LOWER_BOUND.search(passages)
        p_upper = _UPPER_BOUND.search(passages)
        if s_lower and not s_upper and p_upper and not p_lower:
            mismatches.append(f"{s_lower.group(0).lower()} (passage: {p_upper.group(0).lower()})")
        elif s_upper and not s_lower and p_lower and not p_upper:
            mismatches.append(f"{s_upper.group(0).lower()} (passage: {p_lower.group(0).lower()})")
    return mismatches


MAX_UNCITED = 10
_SHOWN_SENTENCE_CHARS = 240


def uncited_claims(answer: str, sources: Sequence[dict], context: str = "") -> List[dict]:
    """Sentences that cite nothing yet state a figure, identifier or quote
    that is in none of the retrieved passages and nowhere else the model was
    given (``context``: the question, the collection overview, table results).
    ``{"sentence": text, "missing": [what was found nowhere]}``, in order, at
    most MAX_UNCITED. Never raises.

    The cited-sentence check above cannot see these: a confident number with
    no citation is the plainest shape of an invented fact. A figure that is in
    some retrieved passage passes even though the sentence cites nothing,
    because models often cite once at the end of a paragraph; the claim is
    "this is in no evidence", not "this sentence forgot its citation". A sum
    or difference the model worked out is reported too, since no passage
    states it, which is the reader's cue to check the arithmetic."""
    try:
        return _uncited(answer or "", list(sources or []), context or "")
    except Exception:  # noqa: BLE001 - a check must never cost the answer
        return []


def _uncited(answer: str, sources: List[dict], context: str) -> List[dict]:
    evidence = " ".join([context, *(str(s.get("text_snippet") or "") for s in sources)])
    # The digits inside an identifier are not figures it states: a register
    # holding "FT-2026-047" does not back "47 spare tablets". Over a whole
    # inlined table that slip let nearly every small number pass. Dates
    # ("2026-09-07") hold no letter, so their parts still count, and the
    # identifiers themselves are still matched whole below.
    have_figures = _figures_in_passage(_IDENTIFIER.sub(" ", evidence))
    compact = _compact(evidence)
    flagged: List[dict] = []
    for start, end in sentences(answer):
        text = answer[start:end]
        if CITATION_GROUP.search(text) or _BARE_LIST_NUMBER.match(text):
            continue
        figures, identifiers, quotes = _claims(text)
        missing = [f for f in figures if f not in have_figures]
        missing += [i for i in identifiers if _compact(i) not in compact]
        missing += [f"“{q}”" for q in quotes if _compact(q) not in compact]
        if not missing:
            continue
        shown = " ".join(text.split())
        if len(shown) > _SHOWN_SENTENCE_CHARS:
            shown = shown[:_SHOWN_SENTENCE_CHARS - 1].rstrip() + "…"
        flagged.append({"sentence": shown, "missing": missing})
        if len(flagged) >= MAX_UNCITED:
            break
    return flagged


def check_answer(answer: str, sources: Sequence[dict]) -> List[dict]:
    """The citation groups whose sentence is not supported, in order:
    ``{"group": n, "sentence": k, "sources": [numbers], "missing": [what was
    not found], "reason": "no_such_source" | "not_in_passage"}``.
    Empty when every cited sentence checks out. Never raises."""
    try:
        return _check(answer or "", list(sources or []))
    except Exception:  # noqa: BLE001 - a check must never cost the answer
        return []


def _check(answer: str, sources: List[dict]) -> List[dict]:
    groups = list(CITATION_GROUP.finditer(answer))
    if not groups:
        return []
    spans = sentences(answer)

    def sentence_of(pos: int) -> Tuple[int, int]:
        for start, end in spans:
            if start <= pos < end:
                return start, end
        return 0, len(answer)

    by_sentence: Dict[Tuple[int, int], List[int]] = {}
    for n, group in enumerate(groups):
        by_sentence.setdefault(sentence_of(group.start()), []).append(n)

    failures: List[dict] = []
    for k, ((start, end), members) in enumerate(by_sentence.items()):
        numbers = sorted({int(x) for n in members for x in _SOURCE_NUMBER.findall(groups[n].group(0))})
        absent = [x for x in numbers if not 1 <= x <= len(sources)]
        if absent:
            failures.extend({"group": n, "sentence": k, "sources": numbers,
                             "missing": [f"Source {x}" for x in absent], "reason": "no_such_source"}
                            for n in members)
            continue
        passages = " ".join(str(sources[x - 1].get("text_snippet") or "") for x in numbers)
        sentence_text = answer[start:end]
        figures, identifiers, quotes = _claims(sentence_text)
        have_figures = _figures_in_passage(passages)
        compact = _compact(passages)
        missing = [f for f in figures if f not in have_figures]
        missing += [i for i in identifiers if _compact(i) not in compact]
        missing += [f"“{q}”" for q in quotes if _compact(q) not in compact]
        if not missing:
            missing = _semantic_mismatches(sentence_text, passages, figures)
        if missing:
            failures.extend({"group": n, "sentence": k, "sources": numbers, "missing": missing,
                             "reason": "not_in_passage"} for n in members)
    failures.sort(key=lambda f: f["group"])
    return failures


def annotate_claim_verification(
    answer: str,
    sources: Sequence[dict],
    context: str = "",
) -> List[dict]:
    """Produce a deterministic per-sentence claim verification ledger.

    Every sentence in ``answer`` is bound to its cited ``[Source N]`` entries
    and their deterministic ``citation_id`` values (when present on ``sources``)
    and classified into one of four states:

    - ``verified``: cites valid source(s) and passes figure/identifier/quote/polarity checks.
    - ``mismatch``: cites source(s), but a cited source is absent or a check failed.
    - ``unverified_synthesis``: cites no source and asserts specifics absent from all evidence.
    - ``narrative``: cites no source and asserts no unsupported specifics.

    Pure deterministic code (no LLM). Never raises.
    """
    try:
        return _annotate_claims(answer or "", list(sources or []), context or "")
    except Exception:  # noqa: BLE001
        return []


def _annotate_claims(answer: str, sources: List[dict], context: str) -> List[dict]:
    if not answer.strip():
        return []
    evidence = " ".join([context, *(str(s.get("text_snippet") or "") for s in sources)])
    all_figures = _figures_in_passage(_IDENTIFIER.sub(" ", evidence))
    all_compact = _compact(evidence)
    out: List[dict] = []

    for start, end in sentences(answer):
        raw_text = answer[start:end]
        shown = " ".join(raw_text.split())
        if not shown or _BARE_LIST_NUMBER.match(raw_text):
            continue

        groups = list(CITATION_GROUP.finditer(raw_text))
        if groups:
            numbers = sorted({int(x) for g in groups for x in _SOURCE_NUMBER.findall(g.group(0))})
            absent = [x for x in numbers if not 1 <= x <= len(sources)]
            if absent:
                out.append({
                    "sentence": shown,
                    "start": start,
                    "end": end,
                    "source_numbers": numbers,
                    "citation_ids": [],
                    "status": "mismatch",
                    "reason": "no_such_source",
                    "missing": [f"Source {x}" for x in absent],
                })
                continue

            cited_sources = [sources[x - 1] for x in numbers]
            citation_ids = [
                str(s["citation_id"])
                for s in cited_sources
                if isinstance(s, dict) and s.get("citation_id")
            ]
            passages = " ".join(str(s.get("text_snippet") or "") for s in cited_sources)
            figures, identifiers, quotes = _claims(raw_text)
            have_figures = _figures_in_passage(passages)
            compact = _compact(passages)
            missing = [f for f in figures if f not in have_figures]
            missing += [i for i in identifiers if _compact(i) not in compact]
            missing += [f"“{q}”" for q in quotes if _compact(q) not in compact]
            reason = "not_in_passage"
            if not missing:
                sem = _semantic_mismatches(raw_text, passages, figures)
                if sem:
                    missing = sem
                    reason = "polarity_mismatch"

            out.append({
                "sentence": shown,
                "start": start,
                "end": end,
                "source_numbers": numbers,
                "citation_ids": citation_ids,
                "status": "mismatch" if missing else "verified",
                "reason": reason if missing else None,
                "missing": missing,
            })
        else:
            figures, identifiers, quotes = _claims(raw_text)
            missing = [f for f in figures if f not in all_figures]
            missing += [i for i in identifiers if _compact(i) not in all_compact]
            missing += [f"“{q}”" for q in quotes if _compact(q) not in all_compact]
            out.append({
                "sentence": shown,
                "start": start,
                "end": end,
                "source_numbers": [],
                "citation_ids": [],
                "status": "unverified_synthesis" if missing else "narrative",
                "reason": "uncited_specifics" if missing else None,
                "missing": missing,
            })

    return out

