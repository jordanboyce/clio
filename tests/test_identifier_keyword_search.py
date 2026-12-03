"""Keyword search keeps identifiers whole as well as in pieces.

The keyword index splits on every character that is not a letter or digit
and drops pieces shorter than two characters. So "QP-8.4" was indexed and
searched as the single word "qp": every quality procedure matched it equally,
and the one it named could rank below the rest. Sibling identifiers that
share their pieces ("7731-204" and "7731-240" with a "204" elsewhere) tied.

Each identifier (letters and digits joined by - _ . / or :, with a digit
somewhere in it) is now also indexed and searched as one joined word, so the
exact identifier outranks passages that only share its pieces.
"""

import sqlite3

from services.bm25_service import BM25Index, TOKENIZER_VERSION


def _ranked(tmp_path, passages, query, top_k=10):
    ix = BM25Index(tmp_path / "bm25.db")
    ix.add_documents_batch(list(passages.items()))
    return [chunk_id for chunk_id, _ in ix.search(query, top_k)]


def test_a_procedure_number_with_one_digit_parts_finds_its_own_procedure(tmp_path):
    passages = {
        "qp-7.1.5": "QP-7.1.5 Monitoring and measuring resources. Calibration intervals for torque wrenches.",
        "qp-8.4": "QP-8.4 Control of externally provided processes. Suppliers are scored every quarter.",
        "qp-8.7": "QP-8.7 Control of nonconforming output. Material review board dispositions.",
        "register": "Document register: QP-7.1.5 rev E, QP-8.7 rev D, QP-8.5 rev B, QP-9.2 rev A.",
    }
    assert _ranked(tmp_path, passages, "QP-8.4")[0] == "qp-8.4"


def test_the_exact_part_number_outranks_a_sibling_that_shares_its_pieces(tmp_path):
    passages = {
        "sibling": "Torque the six screws on the 7731-240 bracket to 45 in-lb; see note 204 for torque wrench use.",
        "exact": "Torque the four screws on the 7731-204 bracket to 32 in-lb using a calibrated wrench.",
        "other": "The 7731-210 cover plate is anodized to Type II.",
    }
    assert _ranked(tmp_path, passages, "7731-204 torque")[0] == "exact"


def test_an_exact_date_outranks_a_passage_with_the_same_numbers_scattered(tmp_path):
    passages = {
        "scattered": "Lot 22 of 2026 shipped in batch 04 after inspection.",
        "exact": "Supplier deviation approved on 2026-04-22 for lots 2604 to 2606.",
    }
    assert _ranked(tmp_path, passages, "2026-04-22")[0] == "exact"


def test_the_pieces_still_match_on_their_own(tmp_path):
    passages = {
        "part": "Bracket assembly P/N 7731-204, revision G.",
        "noise": "Cover plate drawing, revision L.",
    }
    assert _ranked(tmp_path, passages, "7731")[0] == "part"
    assert _ranked(tmp_path, passages, "204 bracket")[0] == "part"


def test_ordinary_hyphenated_words_are_indexed_as_before():
    assert BM25Index._index_terms("first-article inspection") == ["first", "article", "inspection"]
    assert BM25Index._index_terms("state-of-the-art") == ["state", "art"]


def test_an_identifier_adds_one_joined_word_after_its_pieces():
    assert BM25Index._index_terms("see QP-8.4 now") == ["see", "qp", "qp84"]
    assert BM25Index._index_terms("P/N 7731-204.") == ["7731", "204", "7731204"]
    assert BM25Index._index_terms("ERR_4021") == ["err", "4021", "err4021"]


def test_spreadsheet_row_search_terms_are_only_the_pieces():
    # Row search needs every term in some cell; a joined word is in none.
    assert BM25Index._tokenize("7731-204 torque") == ["7731", "204", "torque"]


def test_an_index_built_before_joined_identifiers_is_rebuilt_on_open(tmp_path):
    db = tmp_path / "bm25.db"
    ix = BM25Index(db)
    ix.add_document("c1", "QP-8.4 supplier scoring")
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE bm25_meta SET value = ? WHERE key = 'tokenizer_version'",
                     (str(TOKENIZER_VERSION - 1),))
    assert BM25Index(db).needs_rebuild
