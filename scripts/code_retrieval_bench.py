"""Code retrieval benchmark: does a better header find the right file?

A passage is embedded under a header naming its source
(services/indexing/embedding_text.py). For a file from a repository that
header is the stored name with the punctuation removed: ``services_people.py``
becomes "services people". This measures whether saying more finds more.

The corpus is this repository's own code at a pinned commit, rebuilt with
``git archive`` so the fixture holds only questions. It is indexed the way a
folder sync indexes it: the same scan, the same flattened names, the same
symbol chunker. Each question is labelled with the file that answers it,
and a search scores when a passage of that file is among the results.

Arms, each a different text embedded for the same passages:

  2    recipe 2, as shipped: "services people" then the passage
  3a   the path as it was, the language and the symbol
  3b   3a, then the sentence the file opens with, where it has one

Run it (about ten minutes an arm on a desktop CPU; both models come from
FASTEMBED_CACHE_PATH or <repo>/data/models/fastembed):

    venv/Scripts/python scripts/code_retrieval_bench.py
    venv/Scripts/python scripts/code_retrieval_bench.py --arms 2,3b --json out.json --out out.md

Reading the numbers. The questions were written from the code by people (and
agents) told not to reuse a file's opening comment, but they had read it.
The corpus is one well-commented project: about two code files in three
open with a sentence saying what they are for, where 41% do across the six
repositories measured for the design. So arm 3b is flattered here, and the
breakdown by "the file describes itself" matters more than the total: the
"no" row is what a header can do for a file that says nothing about itself.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "code_retrieval"
EMBEDDING_MODEL = "all-MiniLM-L6-v2"
CATEGORIES = ("where", "how", "behaviour", "setting", "identifier")
ARMS = ("2", "3a", "3b")


# ── The fixture ──────────────────────────────────────────────────────────────

@dataclass
class Fixture:
    version: int
    commit: str
    tag: str
    repositories: Dict[str, List[str]]
    exclude: List[str]
    questions: List[dict]


def load_fixture(fixture_dir: Path = FIXTURE_DIR) -> Fixture:
    raw = json.loads((Path(fixture_dir) / "questions.json").read_text(encoding="utf-8"))
    return Fixture(
        version=int(raw["version"]), commit=raw["commit"], tag=raw.get("tag", ""),
        repositories={k: list(v) for k, v in raw["repositories"].items()},
        exclude=list(raw.get("exclude") or []), questions=list(raw["questions"]),
    )


def in_repository(fixture: Fixture, repository: str, path: str) -> bool:
    roots = fixture.repositories.get(repository, [])
    inside = any(path == root or path.startswith(root.rstrip("/") + "/") for root in roots)
    return inside and not any(part in path.split("/") for part in fixture.exclude)


def validate_fixture(fixture: Fixture, tracked: Optional[Sequence[str]] = None) -> List[str]:
    """Every problem with the fixture, one line each. ``tracked`` is the list
    of files at the pinned commit, when the caller has it."""
    problems: List[str] = []
    ids = [q.get("id") for q in fixture.questions]
    if len(set(ids)) != len(ids):
        problems.append("duplicate question ids")
    known = set(tracked) if tracked is not None else None
    seen = set()
    for q in fixture.questions:
        qid = q.get("id")
        if not (q.get("question") or "").strip():
            problems.append(f"{qid}: no question")
        if q.get("category") not in CATEGORIES:
            problems.append(f"{qid}: unknown category {q.get('category')!r}")
        seen.add(q.get("category"))
        if q.get("repository") not in fixture.repositories:
            problems.append(f"{qid}: unknown repository {q.get('repository')!r}")
            continue
        files = q.get("files") or []
        if not 1 <= len(files) <= 3:
            problems.append(f"{qid}: needs one to three files")
        for path in files:
            if not in_repository(fixture, q["repository"], path):
                problems.append(f"{qid}: {path} is not in the {q['repository']} corpus")
            elif known is not None and path not in known:
                problems.append(f"{qid}: {path} does not exist at {fixture.commit[:7]}")
            if Path(path).name.lower() in (q.get("question") or "").lower():
                problems.append(f"{qid}: the question names its own file")
    missing = set(CATEGORIES) - seen
    if missing:
        problems.append(f"no questions in categories: {sorted(missing)}")
    return problems


# ── The corpus, from the pinned commit ───────────────────────────────────────

def commit_available(commit: str) -> bool:
    done = subprocess.run(["git", "-C", str(REPO_ROOT), "cat-file", "-e", f"{commit}^{{commit}}"],
                          capture_output=True)
    return done.returncode == 0


def tracked_files(commit: str) -> List[str]:
    done = subprocess.run(["git", "-C", str(REPO_ROOT), "ls-tree", "-r", "--name-only", commit],
                          capture_output=True, text=True, check=True)
    return done.stdout.splitlines()


def materialize(fixture: Fixture, target: Path) -> Dict[str, Path]:
    """Write each repository's files at the pinned commit under ``target``.
    Returns ``{repository: its folder}``."""
    roots: Dict[str, Path] = {}
    for name, paths in fixture.repositories.items():
        # The bytes as committed, whatever this machine does to line endings:
        # the same corpus, and so the same passages, on Windows and Linux.
        done = subprocess.run(["git", "-C", str(REPO_ROOT), "-c", "core.autocrlf=false", "archive", "--format=tar",
                               fixture.commit, *paths], capture_output=True, check=True)
        root = target / name
        root.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(done.stdout)) as tar:
            members = [m for m in tar.getmembers()
                       if m.isfile() and not any(part in m.name.split("/") for part in fixture.exclude)]
            tar.extractall(root, members=members)  # noqa: S202 - our own repository's archive
        roots[name] = root
    return roots


# ── What a file says about itself ────────────────────────────────────────────

_NOT_A_DESCRIPTION = re.compile(
    r"(?i)^\s*(copyright|licen[cs]e|spdx|eslint|prettier|@ts-|generated|auto-?generated|do not edit|"
    r"type:\s*ignore|noqa|pylint|flake8|coding[:=]|vim:)")
_WORD = re.compile(r"[A-Za-z]{3,}")


def _tidy(text: str, limit: int = 240) -> str:
    """The opening of a comment as one line, cut at a sentence. The first
    paragraph, and the second too when the first is only a title."""
    line = ""
    for paragraph in re.split(r"\n\s*\n", text.strip()):
        more = " ".join(re.sub(r"^\s*[*#/-]+\s?", "", ln).strip() for ln in paragraph.splitlines()).strip()
        line = " ".join(f"{line} {more}".split())
        if len(_WORD.findall(line)) >= 8 or len(line) >= limit:
            break
    if len(line) <= limit:
        return line
    cut = line[:limit]
    stop = max(cut.rfind(". "), cut.rfind(": "))
    return cut[:stop + 1] if stop > 80 else cut.rsplit(" ", 1)[0]


def leading_description(text: str, suffix: str) -> str:
    """The sentence a file opens with, saying what it is for; "" when it has none.

    A module docstring, a comment block at the top, or in a Vue file the
    comment that opens the template or the script. A licence header, a lint
    directive or fewer than three words is not a description."""
    body = text.lstrip("﻿")
    found = ""
    if suffix == ".py":
        body = re.sub(r"\A(?:\s*#[^\n]*\n)*\s*", "", body) if body.lstrip().startswith("#!") else body.lstrip()
        match = re.match(r'[rRuUbB]{0,2}("""|\'\'\')(.*?)\1', body, flags=re.S)
        if match:
            found = match.group(2)
    if not found and suffix == ".vue":
        # Only a comment that opens the file or the template speaks for the
        # whole component; one further down labels a part of it.
        match = re.match(r"\s*(?:<template[^>]*>\s*)?<!--(.*?)-->", body, flags=re.S)
        if match:
            found = match.group(1)
        else:
            script = re.search(r"<script[^>]*>\s*((?://[^\n]*\n\s*)+|/\*.*?\*/)", body, flags=re.S)
            if script:
                found = script.group(1)
    if not found:
        stripped = body.lstrip()
        block = re.match(r"/\*+(.*?)\*/", stripped, flags=re.S)
        if block:
            found = block.group(1)
        else:
            lines = []
            for line in stripped.splitlines():
                s = line.strip()
                if s.startswith(("//", "#", "--")) and not s.startswith("#!"):
                    lines.append(s)
                elif lines or s:
                    break
            found = "\n".join(lines)
    found = _tidy(found.replace("/*", " ").replace("*/", " "))
    if _NOT_A_DESCRIPTION.match(found) or len(_WORD.findall(found)) < 3:
        return ""
    return found


# ── The header under each arm ────────────────────────────────────────────────

def header(arm: str, *, path: str, stored_name: str, language: Optional[str], symbol: Optional[str],
           description: str) -> str:
    if arm == "2":
        from services.indexing import embedding_text
        return embedding_text.title_from_filename(stored_name)
    parts = [path]
    if language and language not in ("generic", "unknown"):
        parts.append(language)
    if symbol:
        parts.append(symbol)
    first = " · ".join(parts)
    if arm == "3b" and description:
        return f"{first}\n{description}"
    return first


# ── Indexing ─────────────────────────────────────────────────────────────────

@dataclass
class CorpusIndex:
    chunks: List[Any] = field(default_factory=list)          # ChunkMetadata, every repository
    repository_of: Dict[str, str] = field(default_factory=dict)  # document id -> repository
    path_of: Dict[str, str] = field(default_factory=dict)        # document id -> path in the repository
    stored_of: Dict[str, str] = field(default_factory=dict)      # document id -> flattened stored name
    description_of: Dict[str, str] = field(default_factory=dict)  # document id -> its own opening sentence
    files: int = 0
    nothing_to_index: int = 0
    failed: List[str] = field(default_factory=list)


def chunk_corpus(roots: Dict[str, Path], work_dir: Path) -> CorpusIndex:
    """Scan and chunk each repository exactly as a folder sync does."""
    from services.chunker import TextChunker
    from services.document_extractor import DocumentExtractor
    from services.indexing.indexer import DocumentIndexer
    from services.upload_failures import NothingToIndex
    from services.upload_service import UploadService
    from services.vector_store import VectorStore
    from config import settings

    out = CorpusIndex()
    staging = work_dir / "staged"
    staging.mkdir(parents=True, exist_ok=True)

    class _NoEmbedder:
        model_name = EMBEDDING_MODEL
        embedding_dim = 384

    indexer = DocumentIndexer(
        vector_store=VectorStore(work_dir / "scratch-index", embedding_dim=384),
        embedding_service=_NoEmbedder(),
        document_extractor=DocumentExtractor(),
        text_chunker=TextChunker(chunk_size=settings.chunk_size, chunk_overlap=settings.chunk_overlap),
    )
    for repository, root in roots.items():
        for name in UploadService._scan_folder(root).files:
            source = Path(name)
            rel = source.relative_to(root).as_posix()
            stored = rel.replace("/", "_")
            staged = staging / stored
            shutil.copy2(source, staged)
            out.files += 1
            try:
                prepared = indexer.prepare_document(staged, stored, collection_id="bench")
            except NothingToIndex:
                out.nothing_to_index += 1
                continue
            except Exception as exc:  # noqa: BLE001 - counted and named in the report
                out.failed.append(f"{rel}: {type(exc).__name__}: {exc}")
                continue
            if prepared is None:
                continue
            document_id = f"{repository}:{prepared.document_id}"
            for chunk in prepared.chunks:
                chunk.document_id = document_id
                chunk.chunk_id = f"{repository}:{chunk.chunk_id}"
            out.chunks.extend(prepared.chunks)
            out.repository_of[document_id] = repository
            out.path_of[document_id] = rel
            out.stored_of[document_id] = stored
            out.description_of[document_id] = leading_description(
                source.read_text(encoding="utf-8", errors="ignore")[:6000], source.suffix.lower())
    return out


def embedded_texts(corpus: CorpusIndex, arm: str) -> List[str]:
    texts = []
    for chunk in corpus.chunks:
        symbol = chunk.symbol_name
        if symbol and chunk.parent_symbol and chunk.parent_symbol != symbol:
            symbol = f"{chunk.parent_symbol}.{symbol}"
        head = header(arm, path=corpus.path_of[chunk.document_id], stored_name=corpus.stored_of[chunk.document_id],
                      language=chunk.language, symbol=symbol,
                      description=corpus.description_of[chunk.document_id])
        texts.append(f"{head}\n{chunk.text}" if head else chunk.text)
    return texts


def build_indexers(corpus: CorpusIndex, arm: str, index_dir: Path, embedder) -> Dict[str, Any]:
    """One index per repository for one arm. The cross-encoder reads the same
    header the embedder was given, as it does under recipe 2."""
    from unittest.mock import MagicMock

    from services.indexing import embedding_text
    from services.indexing.indexer import DocumentIndexer
    from services.vector_store import VectorStore

    texts = embedded_texts(corpus, arm)
    vectors = embedder.embed_texts(texts)
    text_of = {chunk.chunk_id: text for chunk, text in zip(corpus.chunks, texts)}
    indexers = {}
    for repository in sorted(set(corpus.repository_of.values())):
        rows = [i for i, c in enumerate(corpus.chunks) if corpus.repository_of[c.document_id] == repository]
        store = VectorStore(index_dir / arm / repository, embedding_dim=getattr(embedder, "embedding_dim", 384))
        store.add_chunks([corpus.chunks[i] for i in rows], vectors[rows])
        embedding_text.write_recipe(store.metadata_store, embedding_text.HEADED)
        indexer = DocumentIndexer(vector_store=store, embedding_service=embedder,
                                  document_extractor=MagicMock(), text_chunker=MagicMock())
        indexer._rerank_text_getter = lambda: (lambda result: text_of.get(result.chunk_id, result.text_snippet))
        indexers[repository] = indexer
    return indexers


# ── Scoring ──────────────────────────────────────────────────────────────────

@dataclass
class Outcome:
    question_id: str
    repository: str
    category: str
    described: bool
    rank: Optional[int]   # 1-based rank of the first passage from a labelled file, None if absent
    latency_ms: float
    top_files: List[str]


def run_questions(fixture: Fixture, corpus: CorpusIndex, indexers: Dict[str, Any], *, top_k: int) -> List[Outcome]:
    described_paths = {corpus.path_of[d] for d, text in corpus.description_of.items() if text}
    outcomes = []
    for q in fixture.questions:
        started = time.perf_counter()
        results = indexers[q["repository"]].search(q["question"], top_k=top_k)["results"]
        elapsed = (time.perf_counter() - started) * 1000.0
        paths = [corpus.path_of.get(r.document_id, "") for r in results]
        wanted = set(q["files"])
        rank = next((i for i, p in enumerate(paths, start=1) if p in wanted), None)
        outcomes.append(Outcome(
            question_id=q["id"], repository=q["repository"], category=q["category"],
            described=any(p in described_paths for p in q["files"]), rank=rank, latency_ms=elapsed,
            top_files=list(dict.fromkeys(paths))[:3],
        ))
    return outcomes


def summarize(outcomes: Sequence[Outcome]) -> Dict[str, Any]:
    n = len(outcomes)
    if not n:
        return {"n": 0}
    ranks = [o.rank for o in outcomes]

    def at(k: int) -> float:
        return sum(1 for r in ranks if r is not None and r <= k) / n

    return {
        "n": n,
        "recall@1": round(at(1), 3),
        "recall@5": round(at(5), 3),
        "recall@10": round(at(10), 3),
        "mrr": round(sum(1.0 / r for r in ranks if r) / n, 3),
        "p50_ms": round(statistics.median(o.latency_ms for o in outcomes), 1),
    }


def breakdown(outcomes: Sequence[Outcome]) -> Dict[str, Dict[str, Any]]:
    groups: Dict[str, List[Outcome]] = {"all": list(outcomes)}
    for o in outcomes:
        groups.setdefault(f"repository: {o.repository}", []).append(o)
        groups.setdefault(f"category: {o.category}", []).append(o)
        groups.setdefault("file describes itself: yes" if o.described else "file describes itself: no", []).append(o)
    return {name: summarize(rows) for name, rows in groups.items()}


class _Settings:
    """Set values on the live settings for a block, and put them back."""

    def __init__(self, **overrides):
        self.overrides, self.saved = overrides, {}

    def __enter__(self):
        from config import settings
        for key, value in self.overrides.items():
            self.saved[key] = getattr(settings, key, None)
            setattr(settings, key, value)
        return self

    def __exit__(self, *exc):
        from config import settings
        for key, value in self.saved.items():
            setattr(settings, key, value)
        return False


# ── The run ──────────────────────────────────────────────────────────────────

def prepare_environment() -> Path:
    os.environ.setdefault("CLIO_ENV_FILE", str(FIXTURE_DIR / ".env.does-not-exist"))
    os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="clio-codebench-"))
    os.environ.setdefault("PRIVATE_COLLECTIONS", "false")
    os.environ.setdefault("AUTH_PASSWORD", "")
    os.environ.setdefault("AI_PROVIDER", "")
    os.environ.setdefault("VISION_OCR_PROVIDER", "none")
    cache = os.environ.get("FASTEMBED_CACHE_PATH", "").strip()
    if not cache:
        cache = str(REPO_ROOT / "data" / "models" / "fastembed")
        os.environ["FASTEMBED_CACHE_PATH"] = cache
    Path(cache).mkdir(parents=True, exist_ok=True)
    return Path(cache)


def run_benchmark(fixture: Fixture, *, arms: Sequence[str] = ARMS, top_k: int = 10, reranker: bool = True,
                  log=print) -> Dict[str, Any]:
    cache_dir = prepare_environment()
    import logging

    logging.disable(logging.WARNING)
    from services.embedder import FastEmbedService

    if not commit_available(fixture.commit):
        raise SystemExit(f"Commit {fixture.commit[:12]} ({fixture.tag}) is not in this clone. "
                         f"Fetch it first: git fetch origin tag {fixture.tag}")
    problems = validate_fixture(fixture, tracked_files(fixture.commit))
    if problems:
        raise SystemExit("The fixture has problems:\n  " + "\n  ".join(problems))

    work_dir = Path(tempfile.mkdtemp(prefix="clio-codebench-work-"))
    started = time.perf_counter()
    roots = materialize(fixture, work_dir / "corpus")
    corpus = chunk_corpus(roots, work_dir)
    described = sum(1 for text in corpus.description_of.values() if text)
    log(f"corpus: {len(corpus.path_of)} files, {len(corpus.chunks)} passages, {described} files describe themselves, "
        f"{corpus.nothing_to_index} with nothing to index, {len(corpus.failed)} failed "
        f"({time.perf_counter() - started:.0f} s)")

    embedder = FastEmbedService(EMBEDDING_MODEL, cache_dir=cache_dir)
    configs = [("no reranker", False)] + ([("reranker", True)] if reranker else [])
    if reranker:
        import importlib.util

        spec = importlib.util.spec_from_file_location("retrieval_bench", REPO_ROOT / "scripts" / "retrieval_bench.py")
        doc_bench = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = doc_bench
        spec.loader.exec_module(doc_bench)
        doc_bench.ensure_reranker_model(cache_dir)

    report: Dict[str, Any] = {
        "fixture_version": fixture.version, "commit": fixture.commit, "tag": fixture.tag,
        "embedding_model": EMBEDDING_MODEL, "top_k": top_k,
        "files": len(corpus.path_of), "passages": len(corpus.chunks), "files_describing_themselves": described,
        "questions": len(fixture.questions), "failed_files": corpus.failed, "arms": {},
    }
    for arm in arms:
        t0 = time.perf_counter()
        indexers = build_indexers(corpus, arm, work_dir / "indexes", embedder)
        log(f"arm {arm}: embedded in {time.perf_counter() - t0:.0f} s")
        report["arms"][arm] = {}
        for name, use_reranker in configs:
            with _Settings(enable_reranker=use_reranker):
                outcomes = run_questions(fixture, corpus, indexers, top_k=top_k)
            report["arms"][arm][name] = {
                "summary": breakdown(outcomes),
                "ranks": {o.question_id: o.rank for o in outcomes},
                "top_files": {o.question_id: o.top_files for o in outcomes if o.rank is None},
            }
            log(f"arm {arm}, {name}: {report['arms'][arm][name]['summary']['all']}")
    shutil.rmtree(work_dir, ignore_errors=True)
    return report


def render_markdown(report: Dict[str, Any]) -> str:
    lines = [
        f"# Code retrieval benchmark (fixture v{report['fixture_version']}, {report['tag'] or report['commit'][:7]})",
        "",
        f"{report['files']} files, {report['passages']} passages, {report['questions']} questions, "
        f"{report['embedding_model']}, top {report['top_k']}. "
        f"{report['files_describing_themselves']} files open with a sentence saying what they are for.",
        "",
    ]
    arms = list(report["arms"])
    for config in next(iter(report["arms"].values())):
        lines += [f"## {config.capitalize()}", "",
                  "| Group | n | " + " | ".join(f"R@1 {a} | R@5 {a} | R@10 {a} | MRR {a}" for a in arms) + " |",
                  "| --- | ---: | " + " | ".join("---: | ---: | ---: | ---:" for _ in arms) + " |"]
        groups = report["arms"][arms[0]][config]["summary"]
        for group, first in groups.items():
            cells = []
            for arm in arms:
                s = report["arms"][arm][config]["summary"].get(group, {})
                cells.append(" | ".join(f"{s.get(k, 0):.3f}" for k in ("recall@1", "recall@5", "recall@10", "mrr")))
            lines.append(f"| {group} | {first['n']} | " + " | ".join(cells) + " |")
        lines.append("")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--fixture", type=Path, default=FIXTURE_DIR)
    parser.add_argument("--arms", default=",".join(ARMS), help="which headers to compare: " + ", ".join(ARMS))
    parser.add_argument("--top-k", type=int, default=10)
    parser.add_argument("--no-reranker", action="store_true")
    parser.add_argument("--json", type=Path, help="write the raw numbers here")
    parser.add_argument("--out", type=Path, help="write the markdown report here (also printed)")
    args = parser.parse_args(argv)

    arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    unknown = [a for a in arms if a not in ARMS]
    if unknown:
        parser.error(f"unknown arm(s) {unknown}; choose from {', '.join(ARMS)}")
    report = run_benchmark(load_fixture(args.fixture), arms=arms, top_k=args.top_k,
                           reranker=not args.no_reranker)
    text = render_markdown(report)
    print(text)
    if args.json:
        args.json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
