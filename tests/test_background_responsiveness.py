"""Tests for multi-collection responsiveness while background indexing runs.

Verifies:
- QueryPriorityLock lets interactive queries (Ask/Find in Collection B) jump
  ahead of queued background indexing batches (Collection A) after the single
  in-flight batch finishes.
- PDF figure extraction releases PDFIUM_LOCK before PNG/JPEG encoding runs so
  live page previews in another collection are not stalled behind Pillow compression.
"""

import threading
import time
from pathlib import Path

from services.rw_lock import QueryPriorityLock


def test_query_priority_lock_lets_interactive_query_cut_ahead_of_background_batches():
    lock = QueryPriorityLock()
    order = []
    batch1_entered = threading.Event()
    release_batch1 = threading.Event()
    query_waiting = threading.Event()
    bg_waiting = threading.Event()

    def background_worker():
        with lock.background():
            order.append("bg-1")
            batch1_entered.set()
            release_batch1.wait(timeout=5)
        # Immediately try to take another batch (like embed_texts looping over chunks)
        bg_waiting.set()
        with lock.background():
            order.append("bg-2")

    def second_background_worker():
        batch1_entered.wait(timeout=5)
        with lock.background():
            order.append("bg-3")

    def interactive_query():
        batch1_entered.wait(timeout=5)
        # Ensure second_background_worker is queued before we also wait
        time.sleep(0.03)
        query_waiting.set()
        with lock.interactive():
            order.append("query")

    t_bg1 = threading.Thread(target=background_worker)
    t_bg2 = threading.Thread(target=second_background_worker)
    t_q = threading.Thread(target=interactive_query)
    t_bg1.start()
    t_bg2.start()
    t_q.start()

    assert batch1_entered.wait(timeout=5)
    assert query_waiting.wait(timeout=5)
    # Give interactive_query a moment to enter lock.acquire(priority=True)
    time.sleep(0.05)
    release_batch1.set()

    t_bg1.join(timeout=5)
    t_bg2.join(timeout=5)
    t_q.join(timeout=5)

    assert order[0] == "bg-1"
    # Interactive query must run right after the in-flight batch, ahead of queued bg-2 and bg-3
    assert order[1] == "query"
    assert set(order[2:]) == {"bg-2", "bg-3"}


def test_pdf_figures_encodes_outside_pdfium_lock(monkeypatch):
    from PIL import Image
    from services import figure_extractor
    from services.pdfium_lock import PDFIUM_LOCK

    fake_img = Image.new("RGB", (120, 120), color=(0, 81, 149))

    def fake_chunk_locked(path, start_index, page_count):
        # Verify PDFIUM_LOCK is held during PDFium bitmap reads
        assert PDFIUM_LOCK.acquire(blocking=False)
        PDFIUM_LOCK.release()
        return [(1, [(fake_img, False)])], 0, True

    monkeypatch.setattr(figure_extractor, "_pdf_figure_chunk_locked", fake_chunk_locked)

    # Spy on collector.add to verify PDFIUM_LOCK is NOT held by another thread during encoding:
    # try acquiring from a helper thread while collector.add runs.
    lock_free_during_encode = []
    collector = figure_extractor._Collector()
    orig_add = collector.add

    def checked_add(*args, **kwargs):
        result = []

        def probe():
            got = PDFIUM_LOCK.acquire(blocking=False)
            result.append(got)
            if got:
                PDFIUM_LOCK.release()

        t = threading.Thread(target=probe)
        t.start()
        t.join(timeout=5)
        lock_free_during_encode.append(result[0])
        return orig_add(*args, **kwargs)

    monkeypatch.setattr(collector, "add", checked_add)
    figure_extractor._pdf_figures(Path("dummy.pdf"), {1: "Figure 1: Reactor core"}, collector)

    assert lock_free_during_encode == [True]
    assert len(collector.figures) == 1
    assert collector.figures[0].caption == "Figure 1: Reactor core"
