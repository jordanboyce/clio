"""Load Clio's own models and say where each one runs, and how fast.

    docker exec clio python scripts/gpu_check.py
    python scripts/gpu_check.py --require-gpu     # exit 1 unless all are on a GPU

Loads the embedding model, the reranker and (when installed) Whisper the way
the server does, from the local model cache, and times a short run of each. Nothing
is downloaded when OFFLINE_MODE or HF_HUB_OFFLINE is set, and nothing is
written but the model cache. Use it after starting the :gpu image to see that
the GPU is really used, or to compare COMPUTE_DEVICE=cpu with auto.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _embedding(chunks: int) -> dict:
    from config import settings
    from services.embedder import EmbeddingService, FastEmbedService, FASTEMBED_BACKEND, resolve_local_backend

    model = settings.embedding_model
    backend = resolve_local_backend(model)
    started = time.perf_counter()
    service = FastEmbedService(model) if backend == FASTEMBED_BACKEND else EmbeddingService(model)
    loaded = time.perf_counter() - started
    texts = [f"Passage {i}: the cooling pump seals are inspected each quarter and replaced in spring. " * 8
             for i in range(chunks)]
    service.embed_texts(texts[:32])  # the first batch pays for kernel set-up
    started = time.perf_counter()
    service.embed_texts(texts)
    took = time.perf_counter() - started
    return {"model": model, "backend": backend, "device": service.device, "load_s": round(loaded, 2),
            "chunks_per_s": round(chunks / took)}


def _reranker() -> dict:
    from config import settings
    from services.compute_device import in_use
    from services.reranker import CrossEncoderReranker

    ranker = CrossEncoderReranker(settings.reranker_model)
    items = [{"text": f"Seal replacement schedule, note {i}. " * (2 + i % 10)} for i in range(30)]
    if ranker.rerank_with_status("when are the seals replaced", items, 10)[1] is False:
        return {"model": settings.reranker_model, "device": None, "note": "not loaded (see the server log)"}
    times = []
    for _ in range(10):
        started = time.perf_counter()
        ranker.rerank("when are the seals replaced", items, 10)
        times.append(time.perf_counter() - started)
    times.sort()
    return {"model": settings.reranker_model, "device": in_use().get("reranker"),
            "ms_per_search": round(times[len(times) // 2] * 1000)}


def _whisper() -> dict:
    from importlib.util import find_spec

    if find_spec("faster_whisper") is None:
        return {"device": None, "note": "faster-whisper not installed"}
    import numpy as np

    from config import settings
    from services.audio_transcriber import AudioTranscriber

    transcriber = AudioTranscriber(settings.whisper_model, settings.whisper_device, settings.whisper_compute_type)
    planned = (transcriber.device, transcriber.compute_type)
    transcriber._ensure_loaded()
    # Five seconds of quiet noise with no voice filter, so the model really runs.
    audio = np.random.default_rng(0).normal(0, 0.01, 16000 * 5).astype(np.float32)
    started = time.perf_counter()
    try:
        segments, _ = transcriber._model.transcribe(audio, vad_filter=False, beam_size=1)
        list(segments)
    except RuntimeError as e:
        return {"device": "cpu", "planned": list(planned), "note": f"failed on the GPU: {e}"}
    return {"model": settings.whisper_model, "device": transcriber.device, "compute_type": transcriber.compute_type,
            "run_s": round(time.perf_counter() - started, 2)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--chunks", type=int, default=512, help="passages to embed for the timing (512)")
    parser.add_argument("--require-gpu", action="store_true",
                        help="exit 1 unless every model that loaded is on a GPU")
    args = parser.parse_args()

    import logging

    logging.basicConfig(level=logging.WARNING)
    from services import compute_device

    report = {"compute": compute_device.status()}
    for name, run in (("embedding", lambda: _embedding(args.chunks)), ("reranker", _reranker),
                      ("transcription", _whisper)):
        try:
            report[name] = run()
        except Exception as e:  # noqa: BLE001 - report every part
            report[name] = {"device": None, "error": f"{type(e).__name__}: {e}"}
    reason = compute_device.gpu_unused_reason()
    if reason:
        report["gpu_unused"] = reason
    print(json.dumps(report, indent=2))

    devices = [report[name].get("device") for name in ("embedding", "reranker", "transcription")]
    on_cpu = [d for d in devices if d is not None and d not in ("cuda", "directml")]
    if args.require_gpu and (on_cpu or not any(devices)):
        print("Not every model is on a GPU.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
