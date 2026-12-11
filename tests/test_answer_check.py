"""C4: an Ask answer is checked against the passages it cites, with no model."""

from services.answer_check import check_answer

POLICY = {"text_snippet": "Claims above 400 dollars need a second signature. They must reach accounts "
                          "payable within 60 days, on form TE-1824, or they are refused."}
LEAVE = {"text_snippet": "A leaver's file is held for six years from the last day of employment. "
                         "The schedule took effect on 24 March 2026."}


def test_an_answer_that_matches_its_sources_passes():
    answer = ("Claims above 400 dollars need a second signature [Source 1]. They are due within "
              "60 days on form TE-1824 [Source 1]. A leaver's file is kept for 6 years [Source 2].")
    assert check_answer(answer, [POLICY, LEAVE]) == []


def test_one_altered_figure_marks_that_sentence_only():
    answer = ("Claims above 400 dollars need a second signature [Source 1]. They are due within "
              "90 days [Source 1]. A leaver's file is kept for six years [Source 2].")

    failures = check_answer(answer, [POLICY, LEAVE])

    assert failures == [{"group": 1, "sentence": 1, "sources": [1], "missing": ["90"], "reason": "not_in_passage"}]


def test_an_invented_identifier_or_misquote_is_marked():
    answer = ('Use form TE-1842 [Source 1]. The policy says claims "must reach payroll" [Source 1].')
    failures = check_answer(answer, [POLICY])
    assert [f["missing"] for f in failures] == [["TE-1842"], ["“must reach payroll”"]]


def test_a_source_number_that_does_not_exist_is_marked():
    failures = check_answer("Claims need two signatures [Source 3].", [POLICY, LEAVE])
    assert failures[0]["reason"] == "no_such_source" and failures[0]["missing"] == ["Source 3"]


def test_fair_restatements_raise_no_false_alarm():
    answer = (
        "1. The schedule started on 2026-03-24 [Source 2].\n"
        "2. Files are held for 6 years [Source 2].\n"
        "Claims over $400 need two signatures within sixty days [Source 1, Source 2]."
    )
    assert check_answer(answer, [POLICY, LEAVE]) == []


def test_sentences_without_citations_and_garbage_input_are_left_alone():
    assert check_answer("Seven years, probably.", [POLICY]) == []
    assert check_answer(None, None) == []


def test_where_a_sentence_says_it_read_something_is_not_a_figure():
    """Measured on A2 (llama3.2:3b): "as stated in Source 4" was read as the
    figure 4 and the sentence marked. Locators are not claims."""
    passage = {"text_snippet": "Managers confirm the access of each team member every year."}
    answer = ("Access is reviewed every year, as stated in Source 1 on page 3 of "
              "lakeshore-access-standard-rev-b.pdf [Source 1].")
    assert check_answer(answer, [passage]) == []


# ---- sentences that cite nothing -------------------------------------------

from services.answer_check import MAX_UNCITED, uncited_claims  # noqa: E402


def test_an_uncited_figure_found_in_no_passage_is_reported():
    answer = ("Claims above 400 dollars need a second signature [Source 1]. "
              "The deadline was raised to 45 days in 2025.")
    assert uncited_claims(answer, [POLICY, LEAVE]) == [
        {"sentence": "The deadline was raised to 45 days in 2025.", "missing": ["45", "2025"]}
    ]


def test_an_uncited_identifier_or_quote_found_nowhere_is_reported():
    answer = 'Use form TE-9000. Staff are told to "file it with payroll".'
    assert [f["missing"] for f in uncited_claims(answer, [POLICY])] == [["TE-9000"], ["“file it with payroll”"]]


def test_an_uncited_figure_that_some_passage_states_passes():
    """Models often cite once per paragraph: the sentence before the citation
    is backed by a passage even though it carries no marker itself."""
    answer = "Claims must reach accounts payable within 60 days. Files are held six years [Source 2]."
    assert uncited_claims(answer, [POLICY, LEAVE]) == []


def test_figures_from_the_question_overview_or_tables_are_not_reported():
    answer = "I could not find anything about the 2019 outage at unit U-7. The collection holds 42 documents."
    context = "Was there a 2019 outage at unit U-7?\nCOLLECTION OVERVIEW: 42 documents"
    assert uncited_claims(answer, [POLICY], context) == []
    assert [f["missing"] for f in uncited_claims(answer, [POLICY])] == [["2019", "U-7"], ["42"]]


def test_cited_sentences_and_plain_prose_are_left_to_the_other_check():
    answer = "Claims need a second signature. They are due within 90 days [Source 1]."
    assert uncited_claims(answer, [POLICY]) == []


def test_locators_and_list_numbers_are_not_claims():
    answer = "1. See page 3 of policy-rev-b.pdf for the rule.\n2. The rule applies to everyone."
    assert uncited_claims(answer, [POLICY]) == []


def test_reports_are_capped_shortened_and_garbage_is_harmless():
    many = " ".join(f"Item {n} costs {n * 1000 + 7} dollars." for n in range(1, 20))
    assert len(uncited_claims(many, [POLICY])) == MAX_UNCITED
    long = "The figure is 987654 " + "and so on " * 60 + "."
    assert len(uncited_claims(long, [])[0]["sentence"]) <= 240
    assert uncited_claims(None, None) == []


def test_digits_inside_an_identifier_do_not_back_a_figure():
    """Found by the browser tests: the sample register's "FT-2026-047" let an
    invented "47 spare tablets" pass, and a table full of identifiers let
    almost any small number through."""
    register = '{"assignment_id": "FT-2026-047", "checkout_id": "C-1013", "checkout_date": "2026-09-07"}'
    assert uncited_claims("The desk holds 47 spare tablets.", [], register) == [
        {"sentence": "The desk holds 47 spare tablets.", "missing": ["47"]}
    ]
    # A date's parts still count, and an identifier is still matched whole.
    assert uncited_claims("C-1013 went out on 7 September 2026.", [], register) == []


# ---- word-number normalization & polarity checks ---------------------------

def test_word_numbers_in_cited_and_uncited_answers_are_checked():
    # Passage says "six years"; answer says "seven years" -> caught as 7.
    failures = check_answer("A leaver's file is kept for seven years [Source 2].", [POLICY, LEAVE])
    assert failures == [{"group": 0, "sentence": 0, "sources": [2], "missing": ["7"], "reason": "not_in_passage"}]

    # Compound word numbers ("twenty-five", "two hundred fifty") are normalized.
    failures = check_answer("Claims above two hundred fifty dollars need approval [Source 1].", [POLICY])
    assert failures[0]["missing"] == ["250"] and failures[0]["reason"] == "not_in_passage"

    # Uncited word numbers are also flagged.
    assert uncited_claims("The deadline was raised to forty-five days.", [POLICY]) == [
        {"sentence": "The deadline was raised to forty-five days.", "missing": ["45"]}
    ]


def test_ambiguous_number_words_in_prose_do_not_false_alarm():
    passage = {"text_snippet": "Managers review access every quarter."}
    answer = (
        "One of the requirements is a quarterly review [Source 1]. "
        "Once completed, a single record is filed [Source 1]."
    )
    assert check_answer(answer, [passage]) == []


def test_scale_multipliers_normalize_bidirectionally():
    budget_num = {"text_snippet": "The project budget is $1,500,000 for phase one."}
    budget_words = {"text_snippet": "The project budget is 1.5 million dollars for phase one."}

    assert check_answer("The budget is 1.5 million dollars [Source 1].", [budget_num]) == []
    assert check_answer("The budget is $1,500,000 [Source 1].", [budget_words]) == []

    mismatch = check_answer("The budget is 2.5 million dollars [Source 1].", [budget_num])
    assert mismatch == [{"group": 0, "sentence": 0, "sources": [1], "missing": ["2500000"], "reason": "not_in_passage"}]


def test_polarity_mismatch_catches_unambiguous_inversions():
    mandatory = {"text_snippet": "Employees must submit expense reports within 60 days."}
    prohibited = {"text_snippet": "Personal USB drives are strictly prohibited on company laptops."}

    # Answer negates an affirmative passage.
    neg_fail = check_answer("Employees are not required to submit expense reports [Source 1].", [mandatory])
    assert len(neg_fail) == 1
    assert neg_fail[0]["reason"] == "not_in_passage"
    assert neg_fail[0]["missing"] == ["are not required"]

    # Answer permits what the passage unconditionally prohibits.
    perm_fail = check_answer("Personal USB drives are permitted on company laptops [Source 1].", [prohibited])
    assert len(perm_fail) == 1
    assert perm_fail[0]["reason"] == "not_in_passage"
    assert "permitted" in perm_fail[0]["missing"][0] and "prohibited" in perm_fail[0]["missing"][0]


def test_numeric_bound_inversions_are_flagged():
    within_60 = {"text_snippet": "Claims must reach accounts payable within 60 days."}
    at_least_6 = {"text_snippet": "Records must be retained for at least 6 years."}

    inv1 = check_answer("Claims must reach accounts payable in at least 60 days [Source 1].", [within_60])
    assert len(inv1) == 1 and inv1[0]["reason"] == "not_in_passage"
    assert "at least" in inv1[0]["missing"][0] and "within" in inv1[0]["missing"][0]

    inv2 = check_answer("Records are retained for up to 6 years [Source 1].", [at_least_6])
    assert len(inv2) == 1 and inv2[0]["reason"] == "not_in_passage"
    assert "up to" in inv2[0]["missing"][0] and "at least" in inv2[0]["missing"][0]


def test_polarity_check_leaves_refusals_exceptions_and_restrictions_alone():
    restricted = {"text_snippet": "Only managers may approve travel."}
    with_exception = {"text_snippet": "Backups are never skipped unless approved by ops."}

    assert check_answer("Staff cannot approve travel [Source 1].", [restricted]) == []
    assert check_answer("Backups are approved by ops when skipped [Source 1].", [with_exception]) == []
    assert check_answer("The source does not mention remote work [Source 1].", [restricted]) == []

