"""Managed local LLM runtime (llama.cpp) with hardware-matched model catalog.

Gives Clio a built-in, zero-external-app local model workflow inspired by
Hermes Agent:

1. Profile this machine's GPU (NVIDIA CUDA, Apple Metal, AMD ROCm/Vulkan),
   VRAM / unified memory, system RAM, and free disk space via
   ``services.compute_device.hardware_profile()``.
2. Install and manage the official ``llama.cpp`` server binary
   (``llama-server``) inside ``DATA_DIR/llama-cpp/bin/`` matching the detected
   hardware backend, or reuse an already-installed / already-running server.
3. Rate every curated GGUF model (and any Hugging Face GGUF search result)
   against this machine's real memory budget:
     - ``gpu``       fits cleanly in GPU VRAM or Apple unified memory (fast)
     - ``hybrid``    uses system RAM / partial GPU offload (runs slower)
     - ``too_large`` exceeds usable memory
   Automatically picks the highest-quality quantization (>= 4-bit) that fits.
4. Download GGUF weights into ``DATA_DIR/models/gguf/`` with HTTP Range
   pause/resume, live byte/speed/ETA progress, and free-disk checks.
5. Start, monitor, idle-unload, and auto-wake ``llama-server`` on loopback
   (``127.0.0.1``) so Ask, Find, Reports, and Deep Research work locally with
   no API keys and full ``OFFLINE_MODE`` compatibility once downloaded.
"""

from __future__ import annotations

import collections
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

import httpx

from config import settings
from services import compute_device

logger = logging.getLogger(__name__)

# Headroom reserved for OS + Clio's own embedding/reranker models when sharing
# a single GPU (~0.7 GB) and general compute scratch buffers (~0.6 GB).
_VRAM_RESERVE_GB = 1.2
_RAM_RESERVE_GB = 2.5
_MIN_CTX_SIZE = 4096

# Allowed safe filename pattern for GGUF weights on disk.
_SAFE_GGUF_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}\.gguf$", re.IGNORECASE)
_SAFE_REPO_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,100}/[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")

# Curated open-weight GGUF models well suited to Clio's document Q&A, citation
# grounding, tool calling, and scanned-page vision workloads. Only >= 4-bit
# quantizations are offered (matching Hermes's quality floor).
LLAMACPP_CATALOG: List[Dict[str, Any]] = [
    {
        "id": "qwen3-4b",
        "name": "Qwen 3 4B",
        "family": "Qwen 3",
        "summary": "Fast, compact general model with strong tool calling for laptops and 4–8 GB GPUs.",
        "repo_id": "Qwen/Qwen3-4B-GGUF",
        "params_b": 4.0,
        "active_params_b": 4.0,
        "max_context": 32768,
        "default_context": 16384,
        "tools": True,
        "vision": False,
        "roles": ["fast"],
        "quants": [
            {"quant": "Q4_K_M", "size_gb": 2.5, "pattern": "Q4_K_M"},
            {"quant": "Q6_K", "size_gb": 3.3, "pattern": "Q6_K"},
            {"quant": "Q8_0", "size_gb": 4.3, "pattern": "Q8_0"},
        ],
    },
    {
        "id": "llama-3.2-3b",
        "name": "Llama 3.2 3B Instruct",
        "family": "Llama 3.2",
        "summary": "Lightweight Meta model for quick answers on CPU-only or 4 GB VRAM machines.",
        "repo_id": "bartowski/Llama-3.2-3B-Instruct-GGUF",
        "params_b": 3.2,
        "active_params_b": 3.2,
        "max_context": 32768,
        "default_context": 16384,
        "tools": True,
        "vision": False,
        "roles": ["fast"],
        "quants": [
            {"quant": "Q4_K_M", "size_gb": 2.0, "pattern": "Q4_K_M"},
            {"quant": "Q6_K", "size_gb": 2.6, "pattern": "Q6_K"},
            {"quant": "Q8_0", "size_gb": 3.4, "pattern": "Q8_0"},
        ],
    },
    {
        "id": "gemma-3-4b",
        "name": "Gemma 3 4B Vision",
        "family": "Gemma 3",
        "summary": "Compact multimodal model that reads figures and scanned pages on modest GPUs.",
        "repo_id": "ggml-org/gemma-3-4b-it-GGUF",
        "params_b": 4.3,
        "active_params_b": 4.3,
        "max_context": 32768,
        "default_context": 16384,
        "tools": False,
        "vision": True,
        "roles": ["vision", "fast"],
        "quants": [
            {"quant": "Q4_K_M", "size_gb": 2.5, "pattern": "Q4_K_M"},
            {"quant": "Q8_0", "size_gb": 4.1, "pattern": "Q8_0"},
        ],
    },
    {
        "id": "qwen3-8b",
        "name": "Qwen 3 8B",
        "family": "Qwen 3",
        "summary": "Balanced everyday model for grounded citations, synthesis, and deep search tools.",
        "repo_id": "Qwen/Qwen3-8B-GGUF",
        "params_b": 8.2,
        "active_params_b": 8.2,
        "max_context": 32768,
        "default_context": 32768,
        "tools": True,
        "vision": False,
        "roles": ["quality"],
        "quants": [
            {"quant": "Q4_K_M", "size_gb": 5.0, "pattern": "Q4_K_M"},
            {"quant": "Q6_K", "size_gb": 6.7, "pattern": "Q6_K"},
            {"quant": "Q8_0", "size_gb": 8.7, "pattern": "Q8_0"},
        ],
    },
    {
        "id": "gemma-3-12b",
        "name": "Gemma 3 12B Vision",
        "family": "Gemma 3",
        "summary": "High-accuracy multimodal model for document synthesis, charts, and scanned PDFs.",
        "repo_id": "ggml-org/gemma-3-12b-it-GGUF",
        "params_b": 12.2,
        "active_params_b": 12.2,
        "max_context": 65536,
        "default_context": 32768,
        "tools": False,
        "vision": True,
        "roles": ["vision", "quality"],
        "quants": [
            {"quant": "Q4_K_M", "size_gb": 7.3, "pattern": "Q4_K_M"},
            {"quant": "Q6_K", "size_gb": 9.9, "pattern": "Q6_K"},
            {"quant": "Q8_0", "size_gb": 12.5, "pattern": "Q8_0"},
        ],
    },
    {
        "id": "mistral-nemo-12b",
        "name": "Mistral Nemo 12B Instruct",
        "family": "Mistral",
        "summary": "Reliable long-context instruction follower with clean structured tool calling.",
        "repo_id": "bartowski/Mistral-Nemo-Instruct-2407-GGUF",
        "params_b": 12.2,
        "active_params_b": 12.2,
        "max_context": 65536,
        "default_context": 32768,
        "tools": True,
        "vision": False,
        "roles": ["quality"],
        "quants": [
            {"quant": "Q4_K_M", "size_gb": 7.5, "pattern": "Q4_K_M"},
            {"quant": "Q6_K", "size_gb": 10.1, "pattern": "Q6_K"},
            {"quant": "Q8_0", "size_gb": 13.0, "pattern": "Q8_0"},
        ],
    },
    {
        "id": "qwen3-14b",
        "name": "Qwen 3 14B",
        "family": "Qwen 3",
        "summary": "Strong reasoning and long-document synthesis for 12–24 GB GPUs.",
        "repo_id": "Qwen/Qwen3-14B-GGUF",
        "params_b": 14.8,
        "active_params_b": 14.8,
        "max_context": 65536,
        "default_context": 32768,
        "tools": True,
        "vision": False,
        "roles": ["quality"],
        "quants": [
            {"quant": "Q4_K_M", "size_gb": 9.0, "pattern": "Q4_K_M"},
            {"quant": "Q6_K", "size_gb": 12.1, "pattern": "Q6_K"},
            {"quant": "Q8_0", "size_gb": 15.7, "pattern": "Q8_0"},
        ],
    },
    {
        "id": "qwen3-30b-a3b",
        "name": "Qwen 3 30B-A3B (MoE)",
        "family": "Qwen 3 MoE",
        "summary": "Mixture-of-Experts with only 3B active parameters — workstation quality at laptop speed.",
        "repo_id": "Qwen/Qwen3-30B-A3B-GGUF",
        "params_b": 30.5,
        "active_params_b": 3.3,
        "max_context": 65536,
        "default_context": 32768,
        "tools": True,
        "vision": False,
        "roles": ["best"],
        "quants": [
            {"quant": "Q4_K_M", "size_gb": 18.6, "pattern": "Q4_K_M"},
            {"quant": "Q6_K", "size_gb": 25.1, "pattern": "Q6_K"},
            {"quant": "Q8_0", "size_gb": 32.5, "pattern": "Q8_0"},
        ],
    },
    {
        "id": "gemma-3-27b",
        "name": "Gemma 3 27B Vision",
        "family": "Gemma 3",
        "summary": "Flagship local multimodal model for complex document analysis and visual reasoning.",
        "repo_id": "ggml-org/gemma-3-27b-it-GGUF",
        "params_b": 27.4,
        "active_params_b": 27.4,
        "max_context": 65536,
        "default_context": 32768,
        "tools": False,
        "vision": True,
        "roles": ["best", "vision"],
        "quants": [
            {"quant": "Q4_K_M", "size_gb": 16.5, "pattern": "Q4_K_M"},
            {"quant": "Q6_K", "size_gb": 22.4, "pattern": "Q6_K"},
            {"quant": "Q8_0", "size_gb": 28.7, "pattern": "Q8_0"},
        ],
    },
    {
        "id": "qwen3-32b",
        "name": "Qwen 3 32B",
        "family": "Qwen 3",
        "summary": "Dense 32B research-grade model for 24–48 GB GPUs and Apple Studio workstations.",
        "repo_id": "Qwen/Qwen3-32B-GGUF",
        "params_b": 32.8,
        "active_params_b": 32.8,
        "max_context": 65536,
        "default_context": 32768,
        "tools": True,
        "vision": False,
        "roles": ["best"],
        "quants": [
            {"quant": "Q4_K_M", "size_gb": 19.8, "pattern": "Q4_K_M"},
            {"quant": "Q6_K", "size_gb": 26.9, "pattern": "Q6_K"},
            {"quant": "Q8_0", "size_gb": 34.8, "pattern": "Q8_0"},
        ],
    },
    {
        "id": "llama-3.3-70b",
        "name": "Llama 3.3 70B Instruct",
        "family": "Llama 3.3",
        "summary": "Frontier-class open model for multi-GPU servers and 64–128 GB unified memory Macs.",
        "repo_id": "bartowski/Llama-3.3-70B-Instruct-GGUF",
        "params_b": 70.6,
        "active_params_b": 70.6,
        "max_context": 65536,
        "default_context": 32768,
        "tools": True,
        "vision": False,
        "roles": ["best"],
        "quants": [
            {"quant": "Q4_K_M", "size_gb": 42.5, "pattern": "Q4_K_M"},
            {"quant": "Q6_K", "size_gb": 57.9, "pattern": "Q6_K"},
        ],
    },
]


# ── Hardware memory-fit engine ───────────────────────────────────────────────

def _kv_cache_gb(params_b: float, ctx_size: int) -> float:
    """Approximate KV-cache memory in GB with GQA + flash attention."""
    # Modern GQA models (Llama 3, Qwen 3, Gemma 3) use ~0.04–0.12 GB per 1K ctx
    # depending on depth and KV heads.
    if params_b <= 5:
        per_1k = 0.035
    elif params_b <= 10:
        per_1k = 0.055
    elif params_b <= 18:
        per_1k = 0.075
    elif params_b <= 36:
        per_1k = 0.11
    else:
        per_1k = 0.16
    return round(per_1k * (ctx_size / 1024.0), 2)


def _estimate_tps(active_params_b: float, size_gb: float, params_b: float, fit: str,
                  hardware: Dict[str, Any]) -> Optional[float]:
    """Rough generation speed estimate (tokens/sec) for user orientation."""
    if fit == "too_large":
        return None
    # Effective bytes read per generated token scales with active parameters
    # (critical for MoE models like Qwen3-30B-A3B which only read ~3.3B active).
    ratio = min(1.0, max(0.08, active_params_b / max(params_b, 0.1)))
    active_gb = max(0.5, size_gb * ratio)
    backend = hardware.get("recommended_llama_backend", "cpu")

    if fit == "gpu":
        if backend == "cuda":
            vram_gb = (hardware.get("vram_total_mb") or 0) / 1024.0
            # Typical memory bandwidths: 8 GB (~300 GB/s), 16 GB (~500 GB/s), 24+ GB (~850 GB/s)
            bw = 850.0 if vram_gb >= 22 else (500.0 if vram_gb >= 14 else 300.0)
        elif backend == "metal":
            ram_gb = (hardware.get("ram_total_mb") or 0) / 1024.0
            bw = 400.0 if ram_gb >= 48 else (200.0 if ram_gb >= 24 else 120.0)
        elif backend in ("rocm", "vulkan"):
            bw = 320.0
        else:
            bw = 50.0
        # Real-world utilization is ~55% of peak memory bandwidth
        return round(min(220.0, max(3.0, (bw * 0.55) / active_gb)), 1)

    # Hybrid or CPU+RAM: bounded by system DDR bandwidth (~35–65 GB/s)
    cores = int(hardware.get("cpu_cores") or 4)
    cpu_bw = min(75.0, max(22.0, cores * 4.5))
    return round(min(60.0, max(1.0, (cpu_bw * 0.5) / active_gb)), 1)


def evaluate_model_fit(
    size_gb: float,
    params_b: float,
    active_params_b: Optional[float] = None,
    default_context: int = 16384,
    max_context: int = 32768,
    hardware: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Rate a GGUF model + quant against this machine's detected hardware."""
    hw = hardware or compute_device.hardware_profile()
    active_b = active_params_b or params_b
    vram_total_gb = (hw.get("vram_total_mb") or 0) / 1024.0
    ram_total_gb = (hw.get("ram_total_mb") or 0) / 1024.0
    unified = bool(hw.get("unified_memory"))
    backend = hw.get("recommended_llama_backend", "cpu")

    # Usable VRAM / unified memory after leaving room for OS + Clio embeddings.
    usable_vram_gb = max(0.0, vram_total_gb - _VRAM_RESERVE_GB) if vram_total_gb > 0 else 0.0
    usable_ram_gb = max(0.0, ram_total_gb - _RAM_RESERVE_GB) if ram_total_gb > 0 else 0.0
    # Unified memory shares the same physical pool as system RAM.
    combined_gb = usable_vram_gb if unified else (usable_vram_gb + usable_ram_gb)

    # Pick the largest sensible context window (up to default_context, or shrink
    # down to _MIN_CTX_SIZE if tighter VRAM allows full GPU offload).
    chosen_ctx = default_context
    kv_gb = _kv_cache_gb(params_b, chosen_ctx)
    total_gb = round(size_gb + kv_gb + 0.4, 2)

    if backend != "cpu" and usable_vram_gb > 0:
        if total_gb <= usable_vram_gb:
            fit = "gpu"
            # Grow context toward max_context when plenty of VRAM headroom exists.
            for candidate_ctx in (65536, 32768, 16384):
                if candidate_ctx <= max_context and candidate_ctx > chosen_ctx:
                    cand_kv = _kv_cache_gb(params_b, candidate_ctx)
                    if size_gb + cand_kv + 0.6 <= usable_vram_gb:
                        chosen_ctx = candidate_ctx
                        kv_gb = cand_kv
                        total_gb = round(size_gb + kv_gb + 0.4, 2)
                        break
            fit_label = "Fits in unified memory" if unified else "Fits in GPU"
            ngl = 999
        else:
            # Try shrinking context to 8192 or 4096 to keep the whole model in GPU
            shrunk = False
            for candidate_ctx in (16384, 8192, _MIN_CTX_SIZE):
                if candidate_ctx >= chosen_ctx:
                    continue
                cand_kv = _kv_cache_gb(params_b, candidate_ctx)
                cand_total = round(size_gb + cand_kv + 0.4, 2)
                if cand_total <= usable_vram_gb:
                    chosen_ctx = candidate_ctx
                    kv_gb = cand_kv
                    total_gb = cand_total
                    fit = "gpu"
                    fit_label = "Fits in unified memory" if unified else "Fits in GPU"
                    ngl = 999
                    shrunk = True
                    break
            if not shrunk:
                if total_gb <= combined_gb and combined_gb > 0:
                    fit = "hybrid"
                    if usable_vram_gb >= 2.0 and not unified:
                        # Offload the fraction of layers that comfortably fits in VRAM.
                        frac = max(0.15, min(0.85, (usable_vram_gb - 0.8) / max(size_gb, 0.5)))
                        ngl = max(1, int(round(frac * 40)))
                        fit_label = "Partial GPU + RAM (slower)"
                    else:
                        ngl = 0
                        fit_label = "Uses system RAM (slower)"
                else:
                    fit = "too_large"
                    fit_label = "Too large for this system"
                    ngl = 0
    else:
        # CPU-only system
        if usable_ram_gb > 0 and total_gb <= usable_ram_gb:
            fit = "hybrid"
            fit_label = "Runs on CPU + RAM"
            ngl = 0
        else:
            # Try shrinking context to 8192 / 4096 on smaller RAM systems
            fitted_cpu = False
            for candidate_ctx in (8192, _MIN_CTX_SIZE):
                if candidate_ctx >= chosen_ctx:
                    continue
                cand_kv = _kv_cache_gb(params_b, candidate_ctx)
                cand_total = round(size_gb + cand_kv + 0.4, 2)
                if usable_ram_gb > 0 and cand_total <= usable_ram_gb:
                    chosen_ctx = candidate_ctx
                    kv_gb = cand_kv
                    total_gb = cand_total
                    fit = "hybrid"
                    fit_label = "Runs on CPU + RAM"
                    ngl = 0
                    fitted_cpu = True
                    break
            if not fitted_cpu:
                fit = "too_large"
                fit_label = "Too large for this system"
                ngl = 0

    tps = _estimate_tps(active_b, size_gb, params_b, fit, hw)
    return {
        "fit": fit,
        "fit_label": fit_label,
        "memory_required_gb": total_gb,
        "kv_cache_gb": kv_gb,
        "recommended_ctx": chosen_ctx,
        "recommended_gpu_layers": ngl,
        "estimated_tps": tps,
    }


def pick_best_quant(entry: Dict[str, Any], hardware: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Choose the highest-quality quantization (>= 4-bit) that fits best."""
    quants = entry.get("quants") or []
    # Evaluate all quants from highest quality to smallest
    evaluated = []
    for q in reversed(quants):
        fit_info = evaluate_model_fit(
            size_gb=q["size_gb"],
            params_b=entry["params_b"],
            active_params_b=entry.get("active_params_b"),
            default_context=entry.get("default_context", 16384),
            max_context=entry.get("max_context", 32768),
            hardware=hardware,
        )
        evaluated.append((q, fit_info))
    # Highest quality that fits in GPU
    for q, info in evaluated:
        if info["fit"] == "gpu":
            return q, info
    # Otherwise smallest quant (Q4_K_M) for hybrid/too_large
    return evaluated[-1]


def _guess_params_from_filename(name: str, size_bytes: int) -> float:
    """Estimate parameter count (in billions) from filename or GGUF size."""
    m = re.search(r"(?:^|[-_/])(\d+(?:\.\d+)?)\s*[bB](?:[-_.]|$)", name)
    if m:
        try:
            val = float(m.group(1))
            if 0.1 <= val <= 500:
                return val
        except ValueError:
            pass
    # Fallback: Q4_K_M is roughly ~0.6 GB per billion parameters
    size_gb = size_bytes / (1024 ** 3)
    return round(max(0.5, size_gb / 0.6), 1)


def _guess_quant_from_filename(name: str) -> str:
    m = re.search(r"(IQ[1-4]_[A-Z0-9]+|Q[2-8]_[A-Z0-9_]+|F16|BF16|FP16)", name, re.IGNORECASE)
    return m.group(1).upper() if m else "GGUF"


# ── Download state tracking ──────────────────────────────────────────────────

@dataclass
class DownloadJob:
    id: str
    repo_id: str
    filename: str
    catalog_id: Optional[str] = None
    name: str = ""
    quant: str = ""
    status: str = "downloading"  # downloading | paused | completed | error | cancelled
    downloaded_bytes: int = 0
    total_bytes: int = 0
    speed_bps: float = 0.0
    eta_seconds: Optional[float] = None
    error: Optional[str] = None
    url: str = ""
    dest_path: Optional[Path] = None
    part_path: Optional[Path] = None
    mmproj_filename: Optional[str] = None
    _stop_flag: threading.Event = field(default_factory=threading.Event, repr=False)
    _pause_flag: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_dict(self) -> Dict[str, Any]:
        pct = round((self.downloaded_bytes / self.total_bytes) * 100.0, 1) if self.total_bytes > 0 else 0.0
        return {
            "id": self.id,
            "repo_id": self.repo_id,
            "filename": self.filename,
            "catalog_id": self.catalog_id,
            "name": self.name or self.filename,
            "quant": self.quant,
            "status": self.status,
            "downloaded_bytes": self.downloaded_bytes,
            "total_bytes": self.total_bytes,
            "percent": min(100.0, pct),
            "speed_bps": round(self.speed_bps),
            "eta_seconds": round(self.eta_seconds) if self.eta_seconds is not None else None,
            "error": self.error,
        }


# ── Managed llama.cpp service ────────────────────────────────────────────────

class LlamaCppManager:
    """Manages llama-server binary, GGUF downloads, and local server lifecycle."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen] = None
        self._loaded_model_id: Optional[str] = None
        self._loaded_model_path: Optional[Path] = None
        self._loaded_ctx: int = 0
        self._loaded_ngl: int = 0
        self._started_at: Optional[float] = None
        self._last_used_at: float = 0.0
        self._stderr_tail: Deque[str] = collections.deque(maxlen=60)
        self._downloads: Dict[str, DownloadJob] = {}
        self._runtime_install: Dict[str, Any] = {
            "status": "idle",  # idle | downloading | extracting | completed | error
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "percent": 0.0,
            "message": "",
            "error": None,
        }
        self._idle_timer: Optional[threading.Timer] = None

    # ── Paths & persistence ──────────────────────────────────────────────────

    @property
    def root_dir(self) -> Path:
        return Path(settings.data_dir) / "llama-cpp"

    @property
    def bin_dir(self) -> Path:
        return self.root_dir / "bin"

    @property
    def models_dir(self) -> Path:
        return Path(settings.data_dir) / "models" / "gguf"

    @property
    def registry_path(self) -> Path:
        return self.models_dir / "registry.json"

    @property
    def runtime_meta_path(self) -> Path:
        return self.root_dir / "runtime.json"

    def _ensure_dirs(self) -> None:
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self.models_dir.mkdir(parents=True, exist_ok=True)

    def _read_registry(self) -> Dict[str, Any]:
        if not self.registry_path.exists():
            return {}
        try:
            data = json.loads(self.registry_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def _write_registry(self, data: Dict[str, Any]) -> None:
        self._ensure_dirs()
        tmp = self.registry_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(self.registry_path)

    def _read_runtime_meta(self) -> Dict[str, Any]:
        if not self.runtime_meta_path.exists():
            return {}
        try:
            data = json.loads(self.runtime_meta_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def _write_runtime_meta(self, data: Dict[str, Any]) -> None:
        self._ensure_dirs()
        tmp = self.runtime_meta_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(self.runtime_meta_path)

    # ── Binary discovery & server status ─────────────────────────────────────

    def find_binary(self) -> Optional[Path]:
        """Locate llama-server: explicit env -> managed bin_dir -> system PATH."""
        if settings.llamacpp_binary:
            p = Path(settings.llamacpp_binary)
            if p.is_file():
                return p
        exe_name = "llama-server.exe" if os.name == "nt" else "llama-server"
        managed = self.bin_dir / exe_name
        if managed.is_file():
            return managed
        # Some archives unpack into a subdirectory under bin_dir
        if self.bin_dir.exists():
            for hit in self.bin_dir.rglob(exe_name):
                if hit.is_file():
                    return hit
        on_path = shutil.which("llama-server")
        return Path(on_path) if on_path else None

    @property
    def server_port(self) -> int:
        return int(getattr(settings, "llamacpp_port", 8089) or 8089)

    @property
    def server_base_url(self) -> str:
        configured = (getattr(settings, "llamacpp_base_url", "") or "").strip()
        if configured:
            return configured.rstrip("/")
        return f"http://127.0.0.1:{self.server_port}/v1"

    def _probe_external_server(self) -> Optional[Dict[str, Any]]:
        """Check whether a llama-server is already answering at server_base_url."""
        base = self.server_base_url
        root = base[:-3] if base.endswith("/v1") else base
        try:
            with httpx.Client(timeout=1.5) as client:
                r = client.get(f"{root}/health")
                if r.status_code == 200:
                    models_r = client.get(f"{base}/models")
                    ids = []
                    if models_r.status_code == 200:
                        data = models_r.json()
                        ids = [m.get("id") for m in (data.get("data") or []) if m.get("id")]
                    return {"reachable": True, "models": ids, "base_url": base}
        except Exception:  # noqa: BLE001
            pass
        return None

    def is_managed_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def runtime_status(self) -> Dict[str, Any]:
        binary = self.find_binary()
        meta = self._read_runtime_meta()
        managed_running = self.is_managed_running()
        external = None if managed_running else self._probe_external_server()
        return {
            "installed": binary is not None,
            "binary_path": str(binary) if binary else None,
            "managed": binary is not None and str(binary).startswith(str(self.root_dir)),
            "version": meta.get("version"),
            "backend": meta.get("backend") or compute_device.hardware_profile().get("recommended_llama_backend", "cpu"),
            "running": managed_running or bool(external),
            "managed_running": managed_running,
            "external_server": external,
            "loaded_model": self._loaded_model_id if managed_running else (
                external["models"][0] if external and external.get("models") else None
            ),
            "base_url": self.server_base_url,
            "port": self.server_port,
            "ctx_size": self._loaded_ctx if managed_running else None,
            "gpu_layers": self._loaded_ngl if managed_running else None,
            "install_progress": dict(self._runtime_install),
            "offline_mode": bool(settings.offline_mode),
        }

    # ── Runtime installation (official ggml-org/llama.cpp releases) ──────────

    @staticmethod
    def select_release_asset(assets: List[Dict[str, Any]], os_name: str, arch: str, backend: str) -> Optional[Dict[str, Any]]:
        """Pick the best official llama.cpp release archive for this platform & GPU."""
        names = [(a, str(a.get("name") or "").lower()) for a in assets if a.get("browser_download_url")]

        def find_first(predicates: List[Any]) -> Optional[Dict[str, Any]]:
            for pred in predicates:
                for asset, low in names:
                    if low.endswith((".sha256", ".sig", ".txt")):
                        continue
                    if not (low.endswith(".tar.gz") or low.endswith(".zip") or low.endswith(".tgz")):
                        continue
                    if pred(low):
                        return asset
            return None

        if os_name == "darwin":
            if arch == "arm64":
                return find_first([
                    lambda s: "macos-arm64" in s,
                    lambda s: "darwin" in s and "arm64" in s,
                ])
            return find_first([
                lambda s: "macos-x64" in s,
                lambda s: "darwin" in s and ("x64" in s or "x86_64" in s),
            ])

        if os_name == "windows":
            preds = []
            if backend == "cuda":
                preds.append(lambda s: "win" in s and "cuda" in s and "12" in s and "x64" in s and "cudart" not in s)
                preds.append(lambda s: "win" in s and "cuda" in s and "x64" in s and "cudart" not in s)
            if backend in ("cuda", "vulkan", "rocm"):
                preds.append(lambda s: "win" in s and "vulkan" in s and "x64" in s)
            preds.append(lambda s: "win" in s and "cpu" in s and "x64" in s)
            preds.append(lambda s: "win" in s and "x64" in s and "cudart" not in s)
            return find_first(preds)

        # Linux
        if arch == "arm64":
            return find_first([
                lambda s: "ubuntu" in s and "arm64" in s and "vulkan" in s and backend == "vulkan",
                lambda s: "ubuntu" in s and "arm64" in s,
                lambda s: "linux" in s and "arm64" in s,
            ])

        preds = []
        if backend == "cuda":
            preds.append(lambda s: ("ubuntu" in s or "linux" in s) and "cuda" in s and ("x64" in s or "x86_64" in s))
        if backend in ("vulkan", "rocm", "cuda"):
            preds.append(lambda s: ("ubuntu" in s or "linux" in s) and "vulkan" in s and ("x64" in s or "x86_64" in s))
        preds.append(lambda s: "ubuntu-x64" in s and "vulkan" not in s and "rocm" not in s and "sycl" not in s)
        preds.append(lambda s: ("ubuntu" in s or "linux" in s) and ("x64" in s or "x86_64" in s) and "sycl" not in s)
        return find_first(preds)

    def install_runtime(self, force: bool = False) -> Dict[str, Any]:
        """Start background download & extraction of llama-server for this hardware."""
        if settings.offline_mode:
            raise ValueError(
                "Cannot download llama.cpp in offline mode. Place the llama-server binary in "
                f"{self.bin_dir} or set LLAMACPP_BINARY."
            )
        with self._lock:
            if self._runtime_install["status"] in ("downloading", "extracting"):
                return dict(self._runtime_install)
            if not force and self.find_binary() is not None:
                self._runtime_install = {
                    "status": "completed",
                    "downloaded_bytes": 0,
                    "total_bytes": 0,
                    "percent": 100.0,
                    "message": "llama.cpp runtime is already installed.",
                    "error": None,
                }
                return dict(self._runtime_install)
            self._runtime_install = {
                "status": "downloading",
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "percent": 0.0,
                "message": "Finding the best llama.cpp build for your hardware…",
                "error": None,
            }

        thread = threading.Thread(target=self._run_install_runtime, daemon=True, name="clio-llamacpp-install")
        thread.start()
        return dict(self._runtime_install)

    def _run_install_runtime(self) -> None:
        self._ensure_dirs()
        hw = compute_device.hardware_profile()
        os_name = hw["os"]
        arch = hw["arch"]
        backend = hw["recommended_llama_backend"]
        try:
            headers = {"Accept": "application/vnd.github+json", "User-Agent": "Clio-LocalModels/1.0"}
            with httpx.Client(timeout=30.0, follow_redirects=True, headers=headers) as client:
                rel_resp = client.get("https://api.github.com/repos/ggml-org/llama.cpp/releases/latest")
                rel_resp.raise_for_status()
                release = rel_resp.json()
                tag = str(release.get("tag_name") or "latest")
                assets = release.get("assets") or []
                asset = self.select_release_asset(assets, os_name, arch, backend)
                if not asset:
                    raise RuntimeError(
                        f"No prebuilt llama.cpp archive matched {os_name}/{arch} ({backend}). "
                        "Install llama.cpp with your package manager (e.g. brew install llama.cpp) "
                        "and Clio will detect llama-server automatically."
                    )
                asset_name = str(asset["name"])
                download_url = str(asset["browser_download_url"])
                total_size = int(asset.get("size") or 0)
                with self._lock:
                    self._runtime_install.update({
                        "total_bytes": total_size,
                        "message": f"Downloading {asset_name} ({tag})…",
                    })

                archive_path = self.root_dir / f"{asset_name}.part"
                downloaded = 0
                with client.stream("GET", download_url, timeout=600.0) as resp:
                    resp.raise_for_status()
                    cl = int(resp.headers.get("content-length") or total_size or 0)
                    with self._lock:
                        self._runtime_install["total_bytes"] = cl
                    with open(archive_path, "wb") as fh:
                        for chunk in resp.iter_bytes(chunk_size=262144):
                            fh.write(chunk)
                            downloaded += len(chunk)
                            with self._lock:
                                self._runtime_install["downloaded_bytes"] = downloaded
                                self._runtime_install["percent"] = round((downloaded / cl) * 100.0, 1) if cl else 0.0

            with self._lock:
                self._runtime_install.update({
                    "status": "extracting",
                    "percent": 100.0,
                    "message": f"Extracting {asset_name}…",
                })

            # Extract into a fresh staging directory, then swap into bin_dir.
            staging = self.root_dir / f"bin-staging-{uuid.uuid4().hex[:8]}"
            staging.mkdir(parents=True, exist_ok=True)
            try:
                self._safe_extract(archive_path, staging)
                # Flatten if the archive contains a single top-level directory
                entries = list(staging.iterdir())
                source_dir = entries[0] if len(entries) == 1 and entries[0].is_dir() else staging
                self.stop_server()
                if self.bin_dir.exists():
                    shutil.rmtree(self.bin_dir, ignore_errors=True)
                shutil.move(str(source_dir), str(self.bin_dir))
            finally:
                shutil.rmtree(staging, ignore_errors=True)
                archive_path.unlink(missing_ok=True)

            binary = self.find_binary()
            if not binary:
                raise RuntimeError("Archive extracted, but llama-server executable was not found inside.")
            if os.name != "nt":
                binary.chmod(binary.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

            installed_backend = backend
            low_asset = asset_name.lower()
            if "cuda" in low_asset:
                installed_backend = "cuda"
            elif "vulkan" in low_asset:
                installed_backend = "vulkan"
            elif "macos-arm64" in low_asset:
                installed_backend = "metal"
            elif "rocm" in low_asset:
                installed_backend = "rocm"
            else:
                installed_backend = "cpu"

            self._write_runtime_meta({
                "version": tag,
                "backend": installed_backend,
                "asset": asset_name,
                "binary_path": str(binary),
                "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
            with self._lock:
                self._runtime_install.update({
                    "status": "completed",
                    "percent": 100.0,
                    "message": f"Installed llama.cpp {tag} ({installed_backend}).",
                    "error": None,
                })
        except Exception as e:  # noqa: BLE001
            logger.error(f"llama.cpp runtime install failed: {e}")
            with self._lock:
                self._runtime_install.update({
                    "status": "error",
                    "error": str(e),
                    "message": "Runtime install failed.",
                })

    @staticmethod
    def _safe_extract(archive_path: Path, dest_dir: Path) -> None:
        """Extract tar.gz or zip archive with strict path traversal protection."""
        dest_resolved = dest_dir.resolve()
        name = archive_path.name.lower().removesuffix(".part")
        if name.endswith((".tar.gz", ".tgz")):
            with tarfile.open(archive_path, "r:gz") as tf:
                for member in tf.getmembers():
                    if member.issym() or member.islnk():
                        # Preserve relative intra-directory library symlinks (.so.0 -> .so)
                        link_target = (dest_resolved / Path(member.name).parent / member.linkname).resolve()
                        if not str(link_target).startswith(str(dest_resolved)):
                            continue
                    target = (dest_resolved / member.name).resolve()
                    if not str(target).startswith(str(dest_resolved)):
                        raise ValueError(f"Refusing unsafe archive member: {member.name}")
                    tf.extract(member, dest_resolved, set_attrs=False)
        elif name.endswith(".zip"):
            with zipfile.ZipFile(archive_path, "r") as zf:
                for info in zf.infolist():
                    target = (dest_resolved / info.filename).resolve()
                    if not str(target).startswith(str(dest_resolved)):
                        raise ValueError(f"Refusing unsafe archive member: {info.filename}")
                zf.extractall(dest_resolved)
        else:
            raise ValueError(f"Unsupported archive format: {archive_path.name}")

    # ── Downloaded models & hardware-matched catalog ─────────────────────────

    def list_downloaded_models(self, hardware: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """Every .gguf file in DATA_DIR/models/gguf/, enriched with fit & metadata."""
        hw = hardware or compute_device.hardware_profile()
        reg = self._read_registry()
        models: List[Dict[str, Any]] = []
        if not self.models_dir.exists():
            return models
        running_id = self._loaded_model_id if self.is_managed_running() else None
        for path in sorted(self.models_dir.glob("*.gguf")):
            if not path.is_file() or path.name.lower().startswith("mmproj"):
                continue
            size_bytes = path.stat().st_size
            meta = reg.get(path.name) or {}
            params_b = float(meta.get("params_b") or _guess_params_from_filename(path.name, size_bytes))
            active_params_b = float(meta.get("active_params_b") or params_b)
            fit_info = evaluate_model_fit(
                size_gb=size_bytes / (1024 ** 3),
                params_b=params_b,
                active_params_b=active_params_b,
                default_context=int(meta.get("default_context") or 16384),
                max_context=int(meta.get("max_context") or 32768),
                hardware=hw,
            )
            model_id = meta.get("id") or path.stem
            models.append({
                "id": model_id,
                "filename": path.name,
                "name": meta.get("name") or path.stem,
                "repo_id": meta.get("repo_id") or "",
                "catalog_id": meta.get("catalog_id"),
                "quant": meta.get("quant") or _guess_quant_from_filename(path.name),
                "size_bytes": size_bytes,
                "size_gb": round(size_bytes / (1024 ** 3), 2),
                "params_b": params_b,
                "tools": meta.get("tools", True),
                "vision": meta.get("vision", False),
                "mmproj_filename": meta.get("mmproj_filename"),
                "active": (running_id == model_id or running_id == path.name),
                "configured": (settings.llamacpp_active_model in (model_id, path.name)),
                **fit_info,
            })
        return models

    def catalog_for_hardware(self, hardware: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """Curated model catalog rated, quantized, and ranked for this machine."""
        hw = hardware or compute_device.hardware_profile()
        installed = self.list_downloaded_models(hw)
        installed_by_cat = {m["catalog_id"]: m for m in installed if m.get("catalog_id")}
        active_downloads = {d.catalog_id: d.to_dict() for d in self._downloads.values() if d.catalog_id}

        rows: List[Dict[str, Any]] = []
        for entry in LLAMACPP_CATALOG:
            best_q, best_fit = pick_best_quant(entry, hw)
            all_quants = []
            for q in entry["quants"]:
                q_fit = evaluate_model_fit(
                    size_gb=q["size_gb"],
                    params_b=entry["params_b"],
                    active_params_b=entry.get("active_params_b"),
                    default_context=entry.get("default_context", 16384),
                    max_context=entry.get("max_context", 32768),
                    hardware=hw,
                )
                all_quants.append({**q, **q_fit})

            inst = installed_by_cat.get(entry["id"])
            rows.append({
                "id": entry["id"],
                "name": entry["name"],
                "family": entry["family"],
                "summary": entry["summary"],
                "repo_id": entry["repo_id"],
                "params_b": entry["params_b"],
                "active_params_b": entry.get("active_params_b", entry["params_b"]),
                "max_context": entry["max_context"],
                "tools": entry["tools"],
                "vision": entry["vision"],
                "roles": list(entry.get("roles") or []),
                "selected_quant": best_q["quant"],
                "size_gb": best_q["size_gb"],
                "quants": all_quants,
                "installed": inst is not None,
                "installed_model": inst,
                "download": active_downloads.get(entry["id"]),
                "recommended_for_hardware": False,
                **best_fit,
            })

        # Mark the best GPU-fitting general/quality model (with tools & >=18 tok/s
        # when available) as recommended for this hardware, plus best vision model.
        gpu_tool_candidates = [
            r for r in rows
            if r["fit"] == "gpu" and r["tools"] and (r.get("estimated_tps") or 0) >= 15.0
        ]
        if gpu_tool_candidates:
            # Prefer the largest / highest-capability model that still runs fast in GPU
            best_main = max(gpu_tool_candidates, key=lambda r: (r["params_b"], r.get("estimated_tps") or 0))
            best_main["recommended_for_hardware"] = True
        else:
            # CPU-only or small RAM: recommend the fastest fitting tool-capable model
            fitting = [r for r in rows if r["fit"] != "too_large" and r["tools"]]
            if fitting:
                best_main = min(fitting, key=lambda r: r["size_gb"])
                best_main["recommended_for_hardware"] = True

        # Sort: recommended first, then GPU-fitting (largest capability first),
        # then hybrid/RAM (smallest/fastest first), then too_large.
        def sort_key(r: Dict[str, Any]) -> Tuple[int, int, float]:
            rec_rank = 0 if r["recommended_for_hardware"] else 1
            fit_rank = {"gpu": 0, "hybrid": 1, "too_large": 2}.get(r["fit"], 2)
            size_order = -r["params_b"] if r["fit"] == "gpu" else r["size_gb"]
            return (rec_rank, fit_rank, size_order)

        rows.sort(key=sort_key)
        return rows

    # ── Hugging Face search & GGUF file listing ──────────────────────────────

    def search_huggingface(self, query: str, limit: int = 12) -> List[Dict[str, Any]]:
        if settings.offline_mode:
            raise ValueError("Hugging Face search is disabled in offline mode.")
        q = (query or "").strip()
        if not q:
            return []
        url = "https://huggingface.co/api/models"
        params = {"search": q, "filter": "gguf", "sort": "downloads", "direction": "-1", "limit": min(25, max(1, limit))}
        with httpx.Client(timeout=12.0, follow_redirects=True) as client:
            resp = client.get(url, params=params)
            resp.raise_for_status()
            items = resp.json() or []
        results = []
        for item in items:
            repo_id = item.get("id") or item.get("modelId")
            if not repo_id:
                continue
            results.append({
                "repo_id": repo_id,
                "downloads": int(item.get("downloads") or 0),
                "likes": int(item.get("likes") or 0),
                "last_modified": item.get("lastModified") or "",
                "tags": list(item.get("tags") or [])[:8],
            })
        return results

    def list_repo_gguf_files(self, repo_id: str, hardware: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        if settings.offline_mode:
            raise ValueError("Hugging Face lookup is disabled in offline mode.")
        repo_id = (repo_id or "").strip()
        if not _SAFE_REPO_ID.match(repo_id):
            raise ValueError("Invalid Hugging Face repository id (expected owner/model).")
        hw = hardware or compute_device.hardware_profile()
        url = f"https://huggingface.co/api/models/{repo_id}/tree/main"
        with httpx.Client(timeout=15.0, follow_redirects=True) as client:
            resp = client.get(url)
            resp.raise_for_status()
            tree = resp.json() or []
        files = []
        for entry in tree:
            if entry.get("type") != "file":
                continue
            path = str(entry.get("path") or "")
            if not path.lower().endswith(".gguf") or "/" in path:
                continue
            if path.lower().startswith("mmproj"):
                continue
            # Skip split multi-part shards beyond part 1 in quick picker unless single file
            if re.search(r"-0000[2-9]-of-\d+\.gguf$", path, re.IGNORECASE):
                continue
            size_bytes = int(entry.get("size") or (entry.get("lfs") or {}).get("size") or 0)
            size_gb = round(size_bytes / (1024 ** 3), 2) if size_bytes else 0.0
            params_b = _guess_params_from_filename(f"{repo_id}/{path}", size_bytes)
            fit_info = evaluate_model_fit(size_gb=size_gb, params_b=params_b, hardware=hw)
            files.append({
                "repo_id": repo_id,
                "filename": path,
                "quant": _guess_quant_from_filename(path),
                "size_bytes": size_bytes,
                "size_gb": size_gb,
                "params_b": params_b,
                **fit_info,
            })
        # Sort GPU-fitting first, then by size ascending
        order = {"gpu": 0, "hybrid": 1, "too_large": 2}
        files.sort(key=lambda f: (order.get(f["fit"], 2), f["size_bytes"]))
        return files

    def _resolve_hf_file(self, repo_id: str, quant_pattern: Optional[str] = None,
                         filename: Optional[str] = None) -> Tuple[str, int, Optional[str]]:
        """Resolve exact GGUF filename, byte size, and optional mmproj file in a HF repo."""
        url = f"https://huggingface.co/api/models/{repo_id}/tree/main"
        with httpx.Client(timeout=20.0, follow_redirects=True) as client:
            resp = client.get(url)
            resp.raise_for_status()
            tree = resp.json() or []

        ggufs = []
        mmproj = None
        for entry in tree:
            if entry.get("type") != "file":
                continue
            p = str(entry.get("path") or "")
            if "/" in p or not p.lower().endswith(".gguf"):
                continue
            sz = int(entry.get("size") or (entry.get("lfs") or {}).get("size") or 0)
            if p.lower().startswith("mmproj"):
                if mmproj is None or "f16" in p.lower() or "bf16" in p.lower():
                    mmproj = p
                continue
            ggufs.append((p, sz))

        if filename:
            for p, sz in ggufs:
                if p == filename:
                    return p, sz, mmproj
            raise ValueError(f"File '{filename}' not found in {repo_id}.")

        if not ggufs:
            raise ValueError(f"No .gguf files found in {repo_id}.")

        if quant_pattern:
            pat = quant_pattern.lower()
            for p, sz in ggufs:
                if pat in p.lower():
                    return p, sz, mmproj
        # Fallback: prefer Q4_K_M, else first single GGUF
        for p, sz in ggufs:
            if "q4_k_m" in p.lower():
                return p, sz, mmproj
        return ggufs[0][0], ggufs[0][1], mmproj

    # ── Resumable GGUF download manager ──────────────────────────────────────

    def list_downloads(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [job.to_dict() for job in self._downloads.values()]

    def start_download(
        self,
        catalog_id: Optional[str] = None,
        quant: Optional[str] = None,
        repo_id: Optional[str] = None,
        filename: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Start or resume downloading a catalog model or Hugging Face GGUF."""
        if settings.offline_mode:
            raise ValueError("Model downloads are disabled in offline mode.")
        self._ensure_dirs()

        entry = None
        if catalog_id:
            entry = next((c for c in LLAMACPP_CATALOG if c["id"] == catalog_id), None)
            if not entry:
                raise ValueError(f"Unknown catalog model: {catalog_id}")
            repo_id = entry["repo_id"]
            if not quant:
                best_q, _ = pick_best_quant(entry, compute_device.hardware_profile())
                quant = best_q["quant"]
        elif not repo_id or not _SAFE_REPO_ID.match(repo_id):
            raise ValueError("Provide either catalog_id or a valid Hugging Face repo_id (owner/model).")

        resolved_name, total_bytes, mmproj = self._resolve_hf_file(
            repo_id=repo_id, quant_pattern=quant, filename=filename
        )
        if not _SAFE_GGUF_NAME.match(resolved_name):
            raise ValueError(f"Refusing unsafe GGUF filename: {resolved_name}")

        dest_path = self.models_dir / resolved_name
        if dest_path.exists() and (total_bytes == 0 or dest_path.stat().st_size >= total_bytes):
            # Already completely downloaded
            self._record_model_in_registry(resolved_name, entry, repo_id, quant, mmproj)
            return {
                "id": f"done-{resolved_name}",
                "repo_id": repo_id,
                "filename": resolved_name,
                "catalog_id": catalog_id,
                "name": entry["name"] if entry else dest_path.stem,
                "quant": quant or _guess_quant_from_filename(resolved_name),
                "status": "completed",
                "downloaded_bytes": dest_path.stat().st_size,
                "total_bytes": dest_path.stat().st_size,
                "percent": 100.0,
                "speed_bps": 0,
                "eta_seconds": 0,
                "error": None,
            }

        # Check free disk space (require at least remaining bytes + 512 MB buffer)
        _, disk_free_mb = compute_device._disk_info_mb()
        part_path = self.models_dir / f"{resolved_name}.part"
        existing = part_path.stat().st_size if part_path.exists() else 0
        needed_mb = max(0, (total_bytes - existing) // (1024 * 1024)) + 512
        if disk_free_mb > 0 and needed_mb > disk_free_mb:
            raise ValueError(
                f"Not enough free disk space in DATA_DIR: need ~{needed_mb / 1024:.1f} GB, "
                f"only {disk_free_mb / 1024:.1f} GB free."
            )

        with self._lock:
            for existing_job in self._downloads.values():
                if existing_job.filename == resolved_name and existing_job.status == "downloading":
                    return existing_job.to_dict()

            job_id = uuid.uuid4().hex[:12]
            download_url = f"https://huggingface.co/{repo_id}/resolve/main/{resolved_name}"
            job = DownloadJob(
                id=job_id,
                repo_id=repo_id,
                filename=resolved_name,
                catalog_id=catalog_id,
                name=entry["name"] if entry else Path(resolved_name).stem,
                quant=quant or _guess_quant_from_filename(resolved_name),
                status="downloading",
                downloaded_bytes=existing,
                total_bytes=total_bytes,
                url=download_url,
                dest_path=dest_path,
                part_path=part_path,
                mmproj_filename=mmproj if (entry and entry.get("vision")) else None,
            )
            self._downloads[job_id] = job

        t = threading.Thread(
            target=self._run_download_job,
            args=(job, entry),
            daemon=True,
            name=f"clio-gguf-dl-{job_id[:6]}",
        )
        t.start()
        return job.to_dict()

    def _run_download_job(self, job: DownloadJob, entry: Optional[Dict[str, Any]]) -> None:
        try:
            part_path = job.part_path
            dest_path = job.dest_path
            assert part_path is not None and dest_path is not None
            resume_from = part_path.stat().st_size if part_path.exists() else 0
            headers = {"User-Agent": "Clio-LocalModels/1.0"}
            if resume_from > 0:
                headers["Range"] = f"bytes={resume_from}-"

            with httpx.Client(timeout=httpx.Timeout(30.0, read=120.0), follow_redirects=True, headers=headers) as client:
                with client.stream("GET", job.url) as resp:
                    if resp.status_code == 416:
                        # Range not satisfiable: file may already be complete
                        resume_from = part_path.stat().st_size if part_path.exists() else 0
                    else:
                        resp.raise_for_status()
                        if resp.status_code == 206:
                            mode = "ab"
                            content_len = int(resp.headers.get("content-length") or 0)
                            if content_len:
                                job.total_bytes = resume_from + content_len
                        else:
                            mode = "wb"
                            resume_from = 0
                            content_len = int(resp.headers.get("content-length") or 0)
                            if content_len:
                                job.total_bytes = content_len

                        job.downloaded_bytes = resume_from
                        window_start = time.monotonic()
                        window_bytes = 0

                        with open(part_path, mode) as fh:
                            for chunk in resp.iter_bytes(chunk_size=524288):
                                if job._stop_flag.is_set():
                                    job.status = "cancelled"
                                    return
                                if job._pause_flag.is_set():
                                    job.status = "paused"
                                    job.speed_bps = 0.0
                                    job.eta_seconds = None
                                    return
                                fh.write(chunk)
                                n = len(chunk)
                                job.downloaded_bytes += n
                                window_bytes += n
                                elapsed = time.monotonic() - window_start
                                if elapsed >= 0.4:
                                    job.speed_bps = window_bytes / elapsed
                                    remaining = max(0, job.total_bytes - job.downloaded_bytes)
                                    job.eta_seconds = (remaining / job.speed_bps) if job.speed_bps > 0 else None
                                    window_start = time.monotonic()
                                    window_bytes = 0

            if job._stop_flag.is_set():
                job.status = "cancelled"
                part_path.unlink(missing_ok=True)
                return

            part_path.replace(dest_path)

            # Optional companion vision projector (mmproj) for vision models
            if job.mmproj_filename and _SAFE_GGUF_NAME.match(job.mmproj_filename):
                mm_dest = self.models_dir / job.mmproj_filename
                if not mm_dest.exists():
                    mm_url = f"https://huggingface.co/{job.repo_id}/resolve/main/{job.mmproj_filename}"
                    mm_part = self.models_dir / f"{job.mmproj_filename}.part"
                    try:
                        with httpx.Client(timeout=120.0, follow_redirects=True) as client:
                            with client.stream("GET", mm_url) as r:
                                r.raise_for_status()
                                with open(mm_part, "wb") as mfh:
                                    for c in r.iter_bytes(chunk_size=262144):
                                        mfh.write(c)
                        mm_part.replace(mm_dest)
                    except Exception as me:  # noqa: BLE001
                        logger.warning(f"Optional vision projector download failed ({job.mmproj_filename}): {me}")
                        mm_part.unlink(missing_ok=True)
                        job.mmproj_filename = None

            self._record_model_in_registry(
                job.filename, entry, job.repo_id, job.quant, job.mmproj_filename
            )
            job.status = "completed"
            job.speed_bps = 0.0
            job.eta_seconds = 0
            if job.total_bytes == 0:
                job.total_bytes = job.downloaded_bytes
        except Exception as e:  # noqa: BLE001
            logger.error(f"GGUF download failed ({job.filename}): {e}")
            job.status = "error"
            job.error = str(e)
            job.speed_bps = 0.0
            job.eta_seconds = None

    def _record_model_in_registry(
        self,
        filename: str,
        entry: Optional[Dict[str, Any]],
        repo_id: str,
        quant: Optional[str],
        mmproj_filename: Optional[str],
    ) -> None:
        with self._lock:
            reg = self._read_registry()
            reg[filename] = {
                "id": entry["id"] if entry else Path(filename).stem,
                "name": entry["name"] if entry else Path(filename).stem,
                "catalog_id": entry["id"] if entry else None,
                "repo_id": repo_id,
                "quant": quant or _guess_quant_from_filename(filename),
                "params_b": entry["params_b"] if entry else None,
                "active_params_b": entry.get("active_params_b") if entry else None,
                "default_context": entry.get("default_context", 16384) if entry else 16384,
                "max_context": entry.get("max_context", 32768) if entry else 32768,
                "tools": entry.get("tools", True) if entry else True,
                "vision": entry.get("vision", False) if entry else False,
                "mmproj_filename": mmproj_filename,
                "downloaded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            self._write_registry(reg)

    def pause_download(self, download_id: str) -> Dict[str, Any]:
        with self._lock:
            job = self._downloads.get(download_id)
            if not job:
                raise KeyError(f"Download '{download_id}' not found.")
            job._pause_flag.set()
            if job.status == "downloading":
                job.status = "paused"
            return job.to_dict()

    def resume_download(self, download_id: str) -> Dict[str, Any]:
        with self._lock:
            job = self._downloads.get(download_id)
            if not job:
                raise KeyError(f"Download '{download_id}' not found.")
            if job.status == "downloading":
                return job.to_dict()
            job._pause_flag.clear()
            job._stop_flag.clear()
            job.error = None
            job.status = "downloading"
            entry = next((c for c in LLAMACPP_CATALOG if c["id"] == job.catalog_id), None) if job.catalog_id else None
        t = threading.Thread(target=self._run_download_job, args=(job, entry), daemon=True, name=f"clio-gguf-dl-{job.id[:6]}")
        t.start()
        return job.to_dict()

    def cancel_download(self, download_id: str) -> None:
        with self._lock:
            job = self._downloads.pop(download_id, None)
            if not job:
                raise KeyError(f"Download '{download_id}' not found.")
            job._stop_flag.set()
            if job.part_path:
                job.part_path.unlink(missing_ok=True)

    def delete_model(self, model_id_or_filename: str) -> None:
        """Delete a downloaded GGUF file from disk (stops server if loaded)."""
        models = self.list_downloaded_models()
        match = next(
            (m for m in models if m["id"] == model_id_or_filename or m["filename"] == model_id_or_filename),
            None,
        )
        if not match:
            raise FileNotFoundError(f"Local model '{model_id_or_filename}' not found.")
        if match.get("active"):
            self.stop_server()
        target = self.models_dir / match["filename"]
        if not _SAFE_GGUF_NAME.match(target.name):
            raise ValueError("Invalid model filename.")
        target.unlink(missing_ok=True)
        with self._lock:
            reg = self._read_registry()
            reg.pop(match["filename"], None)
            self._write_registry(reg)
        if settings.llamacpp_active_model in (match["id"], match["filename"]):
            try:
                from services.config_manager import config_manager
                config_manager.update_config({"llamacpp_active_model": ""})
            except Exception:  # noqa: BLE001
                settings.llamacpp_active_model = ""

    # ── Managed llama-server lifecycle ───────────────────────────────────────

    def _resolve_installed_model(self, model_id_or_filename: Optional[str]) -> Optional[Dict[str, Any]]:
        models = self.list_downloaded_models()
        if not models:
            return None
        if model_id_or_filename:
            for m in models:
                if m["id"] == model_id_or_filename or m["filename"] == model_id_or_filename:
                    return m
            return None
        if settings.llamacpp_active_model:
            for m in models:
                if m["id"] == settings.llamacpp_active_model or m["filename"] == settings.llamacpp_active_model:
                    return m
        return models[0]

    def start_server(
        self,
        model_id: Optional[str] = None,
        ctx_size: Optional[int] = None,
        gpu_layers: Optional[int] = None,
        persist_active: bool = True,
    ) -> Dict[str, Any]:
        """Start managed llama-server on loopback with hardware-fitted flags."""
        binary = self.find_binary()
        if not binary:
            raise RuntimeError(
                "llama.cpp runtime is not installed yet. Click 'Install runtime' in Settings -> Local Models "
                "or install llama-server on this machine."
            )
        model = self._resolve_installed_model(model_id)
        if not model:
            raise FileNotFoundError(
                f"Local model '{model_id or ''}' is not downloaded yet."
            )
        model_path = self.models_dir / model["filename"]
        if not model_path.is_file():
            raise FileNotFoundError(f"Model file missing: {model['filename']}")

        resolved_ctx = int(ctx_size or settings.llamacpp_ctx_size or model["recommended_ctx"] or 8192)
        if gpu_layers is not None and gpu_layers >= 0:
            resolved_ngl = int(gpu_layers)
        elif settings.llamacpp_gpu_layers >= 0:
            resolved_ngl = int(settings.llamacpp_gpu_layers)
        else:
            resolved_ngl = int(model["recommended_gpu_layers"])

        # Already running with this exact model & config?
        with self._lock:
            if (self.is_managed_running()
                    and self._loaded_model_id == model["id"]
                    and self._loaded_ctx == resolved_ctx
                    and self._loaded_ngl == resolved_ngl):
                self.touch_activity()
                return self.runtime_status()

        self.stop_server()

        port = self.server_port
        cmd = [
            str(binary),
            "--model", str(model_path),
            "--host", "127.0.0.1",
            "--port", str(port),
            "--ctx-size", str(resolved_ctx),
            "--n-gpu-layers", str(resolved_ngl),
            "--flash-attn", "on",
            "--jinja",
            "--alias", model["id"],
        ]
        if model.get("mmproj_filename"):
            mm_path = self.models_dir / model["mmproj_filename"]
            if mm_path.is_file():
                cmd.extend(["--mmproj", str(mm_path)])

        env = os.environ.copy()
        # Ensure shared libraries beside llama-server (libllama.so, libggml*.so) load on Linux
        if sys.platform.startswith("linux"):
            ld_parts = [str(binary.parent)]
            if env.get("LD_LIBRARY_PATH"):
                ld_parts.append(env["LD_LIBRARY_PATH"])
            env["LD_LIBRARY_PATH"] = ":".join(ld_parts)

        logger.info("Starting llama-server: model=%s ctx=%d ngl=%d port=%d",
                    model["id"], resolved_ctx, resolved_ngl, port)

        with self._lock:
            self._stderr_tail.clear()
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            self._proc = proc
            self._loaded_model_id = model["id"]
            self._loaded_model_path = model_path
            self._loaded_ctx = resolved_ctx
            self._loaded_ngl = resolved_ngl
            self._started_at = time.monotonic()
            self._last_used_at = self._started_at

        # Drain stderr in a daemon thread so the pipe never blocks
        threading.Thread(target=self._drain_stderr, args=(proc,), daemon=True, name="clio-llamacpp-stderr").start()

        # Wait up to 90s for llama-server /health to report ready (large models
        # take several seconds to load into VRAM/RAM).
        health_url = f"http://127.0.0.1:{port}/health"
        deadline = time.monotonic() + 90.0
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                tail = "\n".join(list(self._stderr_tail)[-12:])
                self.stop_server()
                raise RuntimeError(f"llama-server exited early (code {proc.returncode}): {tail}")
            try:
                with httpx.Client(timeout=2.0) as client:
                    r = client.get(health_url)
                    if r.status_code == 200:
                        ready = True
                        break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.5)

        if not ready:
            tail = "\n".join(list(self._stderr_tail)[-12:])
            self.stop_server()
            raise RuntimeError(f"llama-server did not become ready in time. Recent output: {tail}")

        if persist_active:
            try:
                from services.config_manager import config_manager
                config_manager.update_config({"llamacpp_active_model": model["id"]})
            except Exception:  # noqa: BLE001
                settings.llamacpp_active_model = model["id"]

        self.touch_activity()
        return self.runtime_status()

    def _drain_stderr(self, proc: subprocess.Popen) -> None:
        if not proc.stderr:
            return
        try:
            for line in proc.stderr:
                line = line.rstrip()
                if line:
                    self._stderr_tail.append(line)
        except Exception:  # noqa: BLE001
            pass

    def touch_activity(self) -> None:
        """Reset idle auto-unload timer whenever a request uses llama.cpp."""
        with self._lock:
            self._last_used_at = time.monotonic()
            if self._idle_timer is not None:
                self._idle_timer.cancel()
                self._idle_timer = None
            minutes = int(getattr(settings, "llamacpp_idle_unload_minutes", 15) or 0)
            if minutes > 0 and self.is_managed_running():
                timer = threading.Timer(minutes * 60.0, self._idle_unload_check)
                timer.daemon = True
                timer.start()
                self._idle_timer = timer

    def _idle_unload_check(self) -> None:
        minutes = int(getattr(settings, "llamacpp_idle_unload_minutes", 15) or 0)
        if minutes <= 0:
            return
        with self._lock:
            if not self.is_managed_running():
                return
            idle_s = time.monotonic() - self._last_used_at
            if idle_s >= (minutes * 60.0) - 5.0:
                logger.info("Unloading idle llama-server (%s) after %d minutes to free memory",
                            self._loaded_model_id, minutes)
                self.stop_server()

    def ensure_model_running(self, model_id: Optional[str] = None) -> Optional[str]:
        """Ensure llama-server is serving the requested (or active) local model.

        Returns the active model id if managed or external server is ready,
        or None if neither managed binary nor external server is available.
        """
        if self.is_managed_running():
            if not model_id or model_id == self._loaded_model_id:
                self.touch_activity()
                return self._loaded_model_id
            # Requested a different downloaded model -> hot-swap
            if self._resolve_installed_model(model_id):
                self.start_server(model_id, persist_active=False)
                return self._loaded_model_id

        # If an external llama-server is already running at server_base_url, use it
        ext = self._probe_external_server()
        if ext and ext.get("reachable"):
            return model_id or (ext["models"][0] if ext.get("models") else None)

        # Auto-wake managed server if binary + model are installed
        if self.find_binary() is not None and self._resolve_installed_model(model_id) is not None:
            st = self.start_server(model_id, persist_active=False)
            return st.get("loaded_model")
        return None

    def stop_server(self) -> None:
        with self._lock:
            if self._idle_timer is not None:
                self._idle_timer.cancel()
                self._idle_timer = None
            proc = self._proc
            self._proc = None
            self._loaded_model_id = None
            self._loaded_model_path = None
            self._loaded_ctx = 0
            self._loaded_ngl = 0
            self._started_at = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=8.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3.0)
            except Exception:  # noqa: BLE001
                pass

    def shutdown(self) -> None:
        """Stop all downloads and terminate managed llama-server on app exit."""
        with self._lock:
            for job in self._downloads.values():
                job._pause_flag.set()
        self.stop_server()

    def full_status(self) -> Dict[str, Any]:
        """Complete payload for GET /api/local-models/status."""
        hw = compute_device.hardware_profile()
        return {
            "hardware": hw,
            "runtime": self.runtime_status(),
            "downloaded": self.list_downloaded_models(hw),
            "downloads": self.list_downloads(),
            "catalog": self.catalog_for_hardware(hw),
            "settings": {
                "active_model": settings.llamacpp_active_model,
                "port": self.server_port,
                "base_url": self.server_base_url,
                "ctx_size": settings.llamacpp_ctx_size,
                "gpu_layers": settings.llamacpp_gpu_layers,
                "idle_unload_minutes": settings.llamacpp_idle_unload_minutes,
            },
        }


llamacpp_manager = LlamaCppManager()
