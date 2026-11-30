"""What an index job says about the files it did not index.

Measured on six real repositories, most of what did not get indexed was not
a failure: icons, empty files, markup with no words. The rest shared one
cause each. These hold the three things that follow from that: a file with
nothing to search is counted apart from failures, the reason given is the
real one (never read off the file's name), and a file a strict parser turns
down is still read as text.
"""

import hashlib
import json

import numpy as np
import pytest

from services import document_extractor as extractor_module
from services import upload_failures
from services.chunker import TextChunker
from services.document_extractor import DocumentExtractor, is_supported_filename
from services.indexing import DocumentIndexer
from services.upload_failures import NothingToIndex, VisionUnavailable, explain
from services.vector_store import VectorStore

EMBED_DIM = 8
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
                    "0000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")


class FakeEmbedder:
    model_name = "fake-embed"
    embedding_dim = EMBED_DIM

    def embed_texts(self, texts, progress_callback=None):
        if progress_callback:
            progress_callback(len(texts), len(texts))
        return np.array([[b / 255.0 + 0.01 for b in hashlib.sha256(t.encode()).digest()[:EMBED_DIM]]
                         for t in texts], dtype=np.float32)

    def embed_query(self, query):
        return self.embed_texts([query])[0]


@pytest.fixture()
def extractor(monkeypatch):
    """An extractor with no vision model and no OCR engine, whatever this machine has."""
    ex = DocumentExtractor()
    monkeypatch.setattr(ex, "_get_vision_ocr_engine", lambda: None)
    monkeypatch.setattr(ex, "_local_ocr", lambda path, **kw: {})
    monkeypatch.setattr(extractor_module, "get_available_engines", lambda: [])
    return ex


@pytest.fixture()
def indexer(tmp_path, extractor):
    return DocumentIndexer(
        vector_store=VectorStore(index_dir=tmp_path / "indexes", embedding_dim=EMBED_DIM),
        embedding_service=FakeEmbedder(),
        document_extractor=extractor,
        text_chunker=TextChunker(chunk_size=200, chunk_overlap=40),
    )


def _prose(name):
    return (f"{name} describes how the pump station is operated, which valves are opened first, "
            f"and who signs the log at the end of each shift.")


# ── The reason is the real one ──────────────────────────────────────────────


@pytest.mark.parametrize("filename, message", [
    ("first-run-hub-blocked.png", "Something odd happened reading first-run-hub-blocked.png"),
    ("password-policy.docx", "Something odd happened reading password-policy.docx"),
    ("storage limit notes.txt", "Something odd happened reading storage limit notes.txt"),
    ("encrypted-backups.md", "Something odd happened reading /srv/data/encrypted-backups.md"),
])
def test_a_files_name_never_decides_why_it_failed(filename, message):
    said = explain(filename, RuntimeError(message))
    assert said["reason"] == upload_failures.GENERIC_REASON


def test_the_words_of_the_error_still_decide():
    said = explain("blocked-list.pdf", RuntimeError("PDF blocked-list.pdf is encrypted with a password"))
    assert "password" in said["reason"]
    # The name on the error itself is taken out too, not only the one passed in.
    error = OSError(5, "odd failure")
    error.filename = "/srv/staging/t1/hub-blocked.png"
    assert explain("hub-blocked.png", error)["reason"] == upload_failures.GENERIC_REASON


@pytest.mark.parametrize("kind, reason, fix", [
    ("picture", "picture with no text", "vision model"),
    ("picture_unread", "not set up to read pictures", "Turn on OCR"),
    ("empty", "It is empty.", "Nothing to do"),
    ("no_text", "No text was found", "not empty"),
    ("something-new", "No text was found", "not empty"),
])
def test_a_file_with_nothing_to_search_says_which_kind(kind, reason, fix):
    error = NothingToIndex("Could not create any chunks from x", kind=kind)
    said = explain("x", error)
    assert reason in said["reason"] and fix in said["fix"]
    assert upload_failures.retryable(error) is False
    # One uploaded by hand still answers 422 with the reason, as before.
    assert upload_failures.callers_problem(error, "x") is True
    assert isinstance(error, ValueError)


def test_a_vision_model_that_cannot_be_used_is_named_as_the_cause():
    refused = VisionUnavailable("Cannot index image a.png: the vision model could not be used", refused_key=True)
    down = VisionUnavailable("Cannot index image a.png: the vision model could not be used")
    assert "refused this server's key" in explain("a.png", refused)["reason"]
    assert "could not be reached" in explain("a.png", down)["reason"]
    for error in (refused, down):
        assert upload_failures.retryable(error) is True
        # The server's set-up, not the caller's file.
        assert upload_failures.callers_problem(error, "a.png") is False


# ── Pictures ────────────────────────────────────────────────────────────────


def test_a_picture_nothing_here_can_read_is_not_a_failure(tmp_path, extractor):
    icon = tmp_path / "icon.png"
    icon.write_bytes(PNG)
    with pytest.raises(NothingToIndex) as caught:
        extractor.extract_text(icon)
    assert caught.value.kind == "picture_unread"


def test_a_picture_that_was_read_and_has_no_words(tmp_path, extractor, monkeypatch):
    monkeypatch.setattr(extractor_module, "get_available_engines", lambda: ["tesseract"])
    icon = tmp_path / "icon.png"
    icon.write_bytes(PNG)
    with pytest.raises(NothingToIndex) as caught:
        extractor.extract_text(icon)
    assert caught.value.kind == "picture"


class _Refused(Exception):
    status_code = 401


class _Vision:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def describe_image(self, path):
        self.calls += 1
        outcome = self.outcomes.pop(0) if self.outcomes else self.last
        self.last = outcome
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_a_refused_key_is_a_failure_that_names_the_model(tmp_path, extractor, monkeypatch):
    vision = _Vision([_Refused("invalid x-api-key")])
    monkeypatch.setattr(extractor, "_get_vision_ocr_engine", lambda: vision)
    icon = tmp_path / "diagram.png"
    icon.write_bytes(PNG)
    with pytest.raises(VisionUnavailable) as caught:
        extractor.extract_text(icon)
    assert caught.value.refused_key is True
    assert "refused this server's key" in explain("diagram.png", caught.value)["reason"]


def test_a_model_that_keeps_failing_is_left_alone_for_a_while(tmp_path, extractor, monkeypatch):
    vision = _Vision([TimeoutError("timed out")] * 3 + ["A pump diagram."])
    monkeypatch.setattr(extractor, "_get_vision_ocr_engine", lambda: vision)
    icon = tmp_path / "diagram.png"
    icon.write_bytes(PNG)

    for _ in range(10):
        with pytest.raises(VisionUnavailable) as caught:
            extractor.extract_text(icon)
        assert caught.value.refused_key is False
    # Three calls, then none: seven pictures did not each wait for a timeout.
    assert vision.calls == 3

    # When the pause ends the next picture asks again, and one answer clears it.
    monkeypatch.setattr(extractor, "_vision_paused_until", 0.0001)
    assert extractor.extract_text(icon).page_texts == {1: "A pump diagram."}
    assert vision.calls == 4
    assert extractor._vision_failures == 0


def test_a_picture_the_model_describes_is_indexed(tmp_path, extractor, monkeypatch):
    monkeypatch.setattr(extractor, "_get_vision_ocr_engine", lambda: _Vision(["A wiring diagram of pump P-101."]))
    icon = tmp_path / "diagram.png"
    icon.write_bytes(PNG)
    result = extractor.extract_text(icon)
    assert (result.method, result.page_texts[1]) == ("vision", "A wiring diagram of pump P-101.")


# ── Text a strict parser turns down, and text nobody had a reader for ───────


def test_json_with_comments_is_read_as_the_text_it_is(tmp_path, extractor):
    path = tmp_path / "tsconfig.lib.json"
    path.write_text('{\n  // emit declarations for the library build\n  "compilerOptions": {"declaration": true},\n}\n',
                    encoding="utf-8")
    pages = extractor.extract_text(path).page_texts
    assert "emit declarations for the library build" in pages[1]
    assert '"declaration": true' in pages[1]


def test_strict_json_is_still_read_key_by_key(tmp_path, extractor):
    path = tmp_path / "places.geojson"
    path.write_text('{"type": "FeatureCollection", "name": "pump stations"}', encoding="utf-8")
    pages = extractor.extract_text(path).page_texts
    assert pages == {1: "type: FeatureCollection", 2: "name: pump stations"}


@pytest.mark.parametrize("name, text", [
    ("guide.mdx", "# Operating guide\n\nimport { Note } from './note'\n\nOpen valve V-3 before starting the pump."),
    ("NOTES.markdown", "# Notes\n\nOpen valve V-3 before starting the pump."),
    ("fix-seal.patch", "--- a/pump.py\n+++ b/pump.py\n@@ -1 +1 @@\n-seal = None\n+seal = 'replaced, valve V-3'"),
    ("settings.jsonc", '{\n  // valve V-3 opens first\n  "first": "V-3"\n}'),
    ("LICENSE", "Permission is hereby granted to operate valve V-3, free of charge."),
    ("CHANGELOG", "1.2: valve V-3 now opens before the pump starts."),
])
def test_text_files_that_used_to_be_left_out_are_read(tmp_path, extractor, name, text):
    assert is_supported_filename(name)
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    pages = extractor.extract_text(path).page_texts
    assert "V-3" in "\n".join(pages.values())


@pytest.mark.parametrize("name", [".env", ".npmrc", "id_rsa", "server.pem", "font.woff2", "notes.lock", "data"])
def test_what_is_still_left_out(name):
    assert is_supported_filename(name) is False


def test_an_empty_code_file_has_nothing_to_index(tmp_path, extractor):
    path = tmp_path / "__init__.py"
    path.write_text("", encoding="utf-8")
    with pytest.raises(NothingToIndex) as caught:
        extractor.extract_code_chunks(path, "doc1")
    assert caught.value.kind == "empty"


# ── The job ─────────────────────────────────────────────────────────────────


def test_a_job_counts_nothing_to_index_apart_from_its_failures(tmp_path, indexer, monkeypatch):
    import services.upload_service as us

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "guide.txt").write_text(_prose("guide.txt"), encoding="utf-8")
    (repo / "handbook.mdx").write_text("# Handbook\n\n" + _prose("handbook.mdx"), encoding="utf-8")
    (repo / "LICENSE").write_text(_prose("LICENSE"), encoding="utf-8")
    (repo / "tsconfig.json").write_text('{\n  // ' + _prose("tsconfig.json") + '\n  "strict": true,\n}', encoding="utf-8")
    (repo / "__init__.py").write_text("", encoding="utf-8")
    (repo / "empty.txt").write_text("", encoding="utf-8")
    (repo / "blank.html").write_text("<html><head><script>1</script></head><body></body></html>", encoding="utf-8")
    (repo / "logo.png").write_bytes(PNG)
    (repo / "icon-blocked.png").write_bytes(PNG + b"\x00")
    (repo / "bad.unsupported").write_text("nope", encoding="utf-8")
    names = ["guide.txt", "handbook.mdx", "LICENSE", "tsconfig.json", "__init__.py", "empty.txt",
             "blank.html", "logo.png", "icon-blocked.png", "bad.unsupported"]

    job_updates = []
    monkeypatch.setattr(us.app_db, "update_upload_job", lambda job_id, **kw: job_updates.append(kw))
    monkeypatch.setattr(us.collection_service, "add_document", lambda cid, doc_id: None)
    monkeypatch.setattr(us.indexer_manager, "get_indexer", lambda collection_id: indexer)

    service = us.UploadService()
    events = service.subscribe_to_events(job_id=77)
    service._cancel_flags[77] = False
    service._run_local_index(77, [str(repo / n) for n in names], "test-collection", copy_to_library=False)

    final = job_updates[-1]
    assert final["status"] == "completed"
    assert final["processed_files"] == len(names)
    summary = json.loads(final["result_summary"])

    assert summary["documents_processed"] == 4
    assert sorted(d["filename"] for d in indexer.list_documents()) == ["LICENSE", "guide.txt", "handbook.mdx", "tsconfig.json"]

    # One thing went wrong, and it is the only failure listed.
    assert [f["filename"] for f in summary["failed_files"]] == ["bad.unsupported"]
    assert "cannot read this kind of file" in summary["failed_files"][0]["reason"]

    nothing = summary["nothing_to_index"]
    assert nothing["count"] == 5
    assert nothing["kinds"] == {"empty": 2, "no_text": 1, "picture_unread": 2}
    assert sorted(nothing["examples"]["empty"]) == ["__init__.py", "empty.txt"]
    assert sorted(nothing["examples"]["picture_unread"]) == ["icon-blocked.png", "logo.png"]

    collected = []
    while not events.empty():
        collected.append(events.get_nowait())
    kinds = [e.event_type for e in collected]
    assert kinds.count("file_skipped") == 5
    assert kinds.count("file_error") == 1
    assert kinds.count("file_complete") == 4
    assert [k for k in kinds if k.startswith("job_")] == ["job_complete"]


def test_a_job_keeps_only_a_few_names_of_each_kind(tmp_path, indexer, monkeypatch):
    import services.upload_service as us

    paths = []
    for i in range(us._NOTHING_EXAMPLES + 15):
        path = tmp_path / f"icon{i:03d}.png"
        path.write_bytes(PNG + bytes([i]))
        paths.append(str(path))

    job_updates = []
    monkeypatch.setattr(us.app_db, "update_upload_job", lambda job_id, **kw: job_updates.append(kw))
    monkeypatch.setattr(us.collection_service, "add_document", lambda cid, doc_id: None)
    monkeypatch.setattr(us.indexer_manager, "get_indexer", lambda collection_id: indexer)

    service = us.UploadService()
    service._cancel_flags[78] = False
    service._run_local_index(78, paths, "test-collection", copy_to_library=False)

    summary = json.loads(job_updates[-1]["result_summary"])
    nothing = summary["nothing_to_index"]
    assert nothing["count"] == len(paths) and nothing["kinds"] == {"picture_unread": len(paths)}
    assert len(nothing["examples"]["picture_unread"]) == us._NOTHING_EXAMPLES
    assert summary["failed_files"] == [] and summary["documents_processed"] == 0


# ── Files known by their name, below the top of a repository ────────────────


@pytest.mark.parametrize("stored, language", [
    ("api_Dockerfile", "dockerfile"),
    ("services_api_Dockerfile.dev", "dockerfile"),
    ("jot_app_android_.gitignore", "generic"),
    ("api_.env.example", "generic"),
    ("tools_build_Makefile", "makefile"),
    ("Dockerfile", "dockerfile"),
])
def test_a_file_known_by_its_name_is_known_under_its_stored_name(stored, language):
    from services.code_extractor import CodeExtractor, is_code_file

    assert is_code_file(stored) and is_supported_filename(stored)
    assert CodeExtractor().detect_language(stored).value == language


@pytest.mark.parametrize("stored", ["docs_LICENSE", "packages_ui_CHANGELOG", "LICENSE"])
def test_a_licence_below_the_top_is_still_plain_text(stored):
    from services.code_extractor import is_code_file

    assert is_supported_filename(stored) and not is_code_file(stored)


@pytest.mark.parametrize("stored, code", [
    # An extension something reads decides, whatever the name ends in.
    ("notes_makefile.pdf", False),
    ("test_makefile.py", True),
    ("src_CMakeLists.txt", False),
])
def test_an_extension_still_decides_before_the_name(stored, code):
    from services.code_extractor import CodeExtractor, is_code_file

    assert is_code_file(stored) is code
    assert CodeExtractor().detect_language(stored).value != "makefile"


@pytest.mark.parametrize("stored", ["api_.env", "x_.npmrc", "my_notes", "keys_id_rsa"])
def test_a_stored_name_does_not_let_in_what_its_real_name_would_not(stored):
    assert is_supported_filename(stored) is False


def test_a_repository_index_reads_the_dockerfile_in_a_subfolder(tmp_path, indexer, monkeypatch):
    """The whole path: scan by real name, store under the flattened one, index."""
    import services.upload_service as us

    repo = tmp_path / "repo"
    (repo / "api").mkdir(parents=True)
    (repo / "web" / "public").mkdir(parents=True)
    (repo / "Dockerfile").write_text("FROM python:3.12\nRUN pip install clio\n", encoding="utf-8")
    (repo / "api" / "Dockerfile").write_text("FROM node:22\nRUN npm ci --omit=dev\n", encoding="utf-8")
    (repo / "api" / ".gitignore").write_text("node_modules/\ndist/\n", encoding="utf-8")
    (repo / "api" / ".env.example").write_text("PORT=8080\nLOG_LEVEL=info\n", encoding="utf-8")
    (repo / "api" / ".env").write_text("SECRET=do-not-index\n", encoding="utf-8")
    (repo / "api" / "LICENSE").write_text(_prose("LICENSE"), encoding="utf-8")
    (repo / "web" / "public" / "favicon.png").write_bytes(PNG)
    (repo / "web" / "__init__.py").write_text("", encoding="utf-8")

    library = tmp_path / "library"
    library.mkdir()
    job_updates = []
    monkeypatch.setattr(us.app_db, "update_upload_job", lambda job_id, **kw: job_updates.append(kw))
    monkeypatch.setattr(us.collection_service, "add_document", lambda cid, doc_id: None)
    monkeypatch.setattr(us.indexer_manager, "get_indexer", lambda collection_id: indexer)
    monkeypatch.setattr(us.indexer_manager, "get_documents_path", lambda collection_id: library)

    scan = us.UploadService._scan_folder(repo)
    assert not any(f.endswith(".env") for f in scan.files), "a real .env is never queued"

    service = us.UploadService()
    service._cancel_flags[79] = False
    service._run_repo_index(79, scan.files, str(repo), "test-collection")

    summary = json.loads(job_updates[-1]["result_summary"])
    assert summary["failed_files"] == []
    assert sorted(d["filename"] for d in indexer.list_documents()) == [
        "Dockerfile", "api_.env.example", "api_.gitignore", "api_Dockerfile", "api_LICENSE"]
    assert summary["nothing_to_index"]["kinds"] == {"empty": 1, "picture_unread": 1}
    # Nothing of a file that held nothing is left in the library.
    assert sorted(p.name for p in library.iterdir()) == [
        "Dockerfile", "api_.env.example", "api_.gitignore", "api_Dockerfile", "api_LICENSE"]
