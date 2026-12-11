"""INDEX_UNKNOWN_TEXT_FILES: safe UTF-8 plain-text fallback for unrecognized extensions."""

from __future__ import annotations

import io
from pathlib import Path

import config
from services.document_extractor import (
    DocumentExtractor,
    is_supported_file,
    is_supported_upload,
)


def test_unknown_extensions_are_refused_by_default(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(config.settings, "index_unknown_text_files", False)
    deck = tmp_path / "reactor_core.inp"
    deck.write_text("TITLE INL TEST DECK\nPOWER 1200 MW\n", encoding="utf-8")

    assert is_supported_file(deck) is False
    buf = io.BytesIO(deck.read_bytes())
    assert is_supported_upload(deck.name, buf) is False
    assert buf.tell() == 0


def test_utf8_unknown_extension_is_accepted_and_extracted_when_enabled(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(config.settings, "index_unknown_text_files", True)
    deck = tmp_path / "reactor_core.inp"
    content = "TITLE INL TEST DECK\nPOWER 1200 MW — thermal limit\n"
    deck.write_text(content, encoding="utf-8")

    assert is_supported_file(deck) is True
    buf = io.BytesIO(deck.read_bytes())
    assert is_supported_upload(deck.name, buf) is True
    assert buf.tell() == 0

    extractor = DocumentExtractor()
    result = extractor.extract_text(deck)
    assert result.method == "text"
    joined = "\n".join(result.values())
    assert "INL TEST DECK" in joined
    assert "1200 MW" in joined


def test_binary_files_executables_and_secrets_are_always_refused(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(config.settings, "index_unknown_text_files", True)

    # Binary content (NUL byte) under an unknown extension
    binary_dat = tmp_path / "dump.dat"
    binary_dat.write_bytes(b"HEADER\x00\x01\x02BINARY")
    assert is_supported_file(binary_dat) is False

    # Invalid UTF-8 bytes
    bad_utf8 = tmp_path / "raw.out"
    bad_utf8.write_bytes(b"\xff\xfe\xfd\xfc")
    assert is_supported_file(bad_utf8) is False

    # Secret / key files and executables even if they contain valid UTF-8 text
    for forbidden_name in (".env", ".env.production", "server.pem", "private.key", "id_rsa", "payload.exe", "archive.zip"):
        f = tmp_path / forbidden_name
        f.write_text("SECRET_KEY=super-secret\n", encoding="utf-8")
        assert is_supported_file(f) is False, forbidden_name
        buf = io.BytesIO(f.read_bytes())
        assert is_supported_upload(forbidden_name, buf) is False, forbidden_name
        assert buf.tell() == 0
