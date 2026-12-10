"""Where Clio's own models run: a GPU when this install can drive one, else the CPU.

Three models run inside Clio rather than behind an endpoint: the embedding
model and the search reranker (ONNX on onnxruntime through fastembed, or
PyTorch through sentence-transformers) and Whisper for recordings
(CTranslate2). The chat model is not one of them: Ollama, or whatever serves
it, picks its own hardware.

COMPUTE_DEVICE decides for all three:

  auto      a GPU when the installed runtime can drive one, else the CPU
  cpu       never a GPU
  cuda      an NVIDIA GPU through CUDA
  directml  any DirectX 12 GPU on Windows (embedding and reranker only:
            Whisper and PyTorch have no DirectML backend)

A GPU that cannot be used never stops the app: the model loads on the CPU and
the readiness report says why (``status()``). Whether a GPU can be used depends
on the install as much as on the hardware. The default packages carry no GPU
code (onnxruntime is the CPU build, PyTorch comes from its CPU index), so the
:gpu image swaps in CUDA builds of all three, and a native install swaps
onnxruntime for onnxruntime-gpu or onnxruntime-directml (requirements-gpu.txt).

Which GPU: the first one the runtime sees. CUDA_VISIBLE_DEVICES picks another,
or several for different processes, as it does for any CUDA program.
"""

from __future__ import annotations

import functools
import logging
import shutil
import subprocess
import sys
import threading
from importlib import metadata
from importlib.util import find_spec
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

logger = logging.getLogger(__name__)

SETTINGS = ("auto", "cpu", "cuda", "directml")

CPU_PROVIDER = "CPUExecutionProvider"
CUDA_PROVIDER = "CUDAExecutionProvider"
DML_PROVIDER = "DmlExecutionProvider"
# What `auto` tries, best first.
_GPU_PROVIDERS = {"cuda": CUDA_PROVIDER, "directml": DML_PROVIDER}
_PROVIDER_NAMES = {CUDA_PROVIDER: "cuda", DML_PROVIDER: "directml", CPU_PROVIDER: "cpu"}

OnnxProvider = Union[str, Tuple[str, Dict[str, Any]]]

# What each model actually ended up on, filled in as they load, so the
# report says "cpu" for a GPU session that onnxruntime quietly moved back.
_in_use: Dict[str, str] = {}
_in_use_lock = threading.Lock()
_warned: set = set()


def setting() -> str:
    """COMPUTE_DEVICE, lower-cased; anything unknown reads as auto."""
    from config import settings

    value = (getattr(settings, "compute_device", "auto") or "auto").strip().lower()
    return value if value in SETTINGS else "auto"


def _warn_once(key: str, message: str) -> None:
    if key not in _warned:
        _warned.add(key)
        logger.warning(message)


# ── What is installed and what is there ─────────────────────────────────────

def onnxruntime_package() -> Optional[str]:
    """Which onnxruntime build is installed ("onnxruntime-gpu 1.29.0"), or None."""
    for dist in ("onnxruntime-gpu", "onnxruntime-directml", "onnxruntime"):
        try:
            return f"{dist} {metadata.version(dist)}"
        except metadata.PackageNotFoundError:
            continue
    return None


@functools.lru_cache(maxsize=1)
def onnx_available_providers() -> Tuple[str, ...]:
    """The execution providers the installed onnxruntime was built with.

    Built with, not able to run: the CUDA provider is listed whether or not a
    driver and the CUDA libraries are there. What a session actually got is
    read back from the session (``session_device``).
    """
    if find_spec("onnxruntime") is None:
        return ()
    try:
        import onnxruntime

        return tuple(onnxruntime.get_available_providers())
    except Exception as e:  # noqa: BLE001 - a broken wheel reads as CPU-only
        logger.warning(f"onnxruntime is installed but unusable: {e}")
        return ()


@functools.lru_cache(maxsize=1)
def nvidia_gpus() -> Tuple[str, ...]:
    """Names of the NVIDIA GPUs nvidia-smi can see, or () without it.

    Only for the report: it tells "no GPU here" from "a GPU this install
    cannot use". Asked once per process; nvidia-smi ships with the driver,
    and the NVIDIA container runtime puts it into a container it gives a GPU.
    """
    exe = shutil.which("nvidia-smi")
    if not exe:
        return ()
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,memory.total", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    if out.returncode != 0:
        return ()
    return tuple(line.strip().replace(", ", " (", 1) + ")" if ", " in line else line.strip()
                 for line in out.stdout.splitlines() if line.strip())


def prepare_cuda_libraries() -> None:
    """Load CUDA and cuDNN installed as pip packages into this process.

    The nvidia-*-cu12 wheels put the libraries under site-packages, where
    nothing on the library path points, so neither onnxruntime-gpu nor
    CTranslate2 (Whisper) finds them. onnxruntime 1.21+ can load them from
    there; once loaded, both use them. In the :gpu image they are on the
    library path already and this changes nothing. Done once per process,
    before the first GPU model; a no-op without onnxruntime-gpu.
    """
    if "cuda-preload" in _warned:
        return
    _warned.add("cuda-preload")
    if find_spec("onnxruntime") is None:
        return
    try:
        import onnxruntime

        preload = getattr(onnxruntime, "preload_dlls", None)
        if preload is not None:
            # Its default order: a CUDA PyTorch's own copies (Windows), then
            # the nvidia pip packages, then the system's library path.
            preload()
    except Exception as e:  # noqa: BLE001 - the session reports what it got
        logger.debug(f"onnxruntime.preload_dlls failed: {e}")


# ── Choosing ────────────────────────────────────────────────────────────────

def onnx_gpu_provider() -> Optional[str]:
    """The GPU execution provider COMPUTE_DEVICE asks for and this onnxruntime
    has, or None for the CPU."""
    choice = setting()
    if choice == "cpu":
        return None
    available = onnx_available_providers()
    if choice == "auto":
        for provider in (CUDA_PROVIDER, DML_PROVIDER):
            if provider in available:
                return provider
        return None
    provider = _GPU_PROVIDERS[choice]
    if provider in available:
        return provider
    _warn_once(
        f"onnx-{choice}",
        f"COMPUTE_DEVICE={choice}, but the installed {onnxruntime_package() or 'onnxruntime'} has no "
        f"{provider}; the embedding model and reranker run on the CPU. Install "
        + ("onnxruntime-gpu" if choice == "cuda" else "onnxruntime-directml")
        + " in place of onnxruntime (requirements-gpu.txt), or use the :gpu image.",
    )
    return None


def onnx_providers() -> List[OnnxProvider]:
    """Execution providers for an onnxruntime session, best first, always
    ending with the CPU so an operator the GPU lacks still runs."""
    provider = onnx_gpu_provider()
    if provider is None:
        return [CPU_PROVIDER]
    if provider == CUDA_PROVIDER:
        prepare_cuda_libraries()
        # Grow the GPU memory pool by what is asked for, not in powers of two:
        # an embedding model needs a few hundred MB, and the GPU may be shared
        # with the model that writes the answers.
        return [(CUDA_PROVIDER, {"device_id": 0, "arena_extend_strategy": "kSameAsRequested"}), CPU_PROVIDER]
    # DirectML's adapter 0 is the one driving the display: on a laptop, the
    # integrated GPU, which embedded slower than the CPU on a test machine with
    # an NVIDIA card beside it (21 against 38 passages a second; the NVIDIA
    # adapter did 205). Windows' own "high performance" choice is the
    # discrete card where there is one.
    return [(provider, {"performance_preference": "high_performance", "device_filter": "gpu"}), CPU_PROVIDER]


def cpu_providers() -> List[OnnxProvider]:
    """For a session that only fetches a model (a prefetch): no GPU memory."""
    return [CPU_PROVIDER]


def uses_gpu(providers: Sequence[OnnxProvider]) -> bool:
    return any((p[0] if isinstance(p, tuple) else p) != CPU_PROVIDER for p in providers)


def session_device(model: Any) -> str:
    """What a loaded fastembed model really runs on: cuda, directml or cpu.

    fastembed keeps the onnxruntime session a level or two down
    (``TextEmbedding.model.model``); the first provider the session holds is
    the one it runs on. onnxruntime moves a session to the CPU when the
    GPU's libraries will not load, and says so only in a log line, so this is
    the answer to trust, not what was asked for.
    """
    node = model
    for _ in range(4):
        if node is None:
            break
        get = getattr(node, "get_providers", None)
        if callable(get):
            try:
                providers = get()
            except Exception:  # noqa: BLE001
                break
            return _PROVIDER_NAMES.get(providers[0], providers[0]) if providers else "cpu"
        node = getattr(node, "model", None)
    return "unknown"


def _torch_cuda_problem() -> Optional[str]:
    """Why this PyTorch cannot run on the CUDA GPU, or None when it can.

    is_available() is not enough: a PyTorch build carries kernels for a list
    of GPU generations, and on a card outside it (a 2016 GTX 10xx under a
    CUDA 12.8 build) every model call fails with "no kernel image". Asked of
    the first GPU, the one a model loads on.
    """
    try:
        import torch

        if not torch.cuda.is_available():
            return "this PyTorch cannot reach a CUDA GPU"
        major, minor = torch.cuda.get_device_capability(0)
        arches = torch.cuda.get_arch_list()
        sm = major * 10 + minor
        # Exact kernels (sm_XY), or PTX for an earlier generation that the
        # driver compiles for this one (compute_XY at or below the card's).
        for arch in arches:
            kind, _, number = arch.partition("_")
            if number.isdigit() and ((kind == "sm" and int(number) == sm)
                                     or (kind == "compute" and int(number) <= sm)):
                return None
        return (f"this PyTorch has no kernels for {torch.cuda.get_device_name(0)} "
                f"(sm_{sm}; built for {', '.join(arches) or 'none'})")
    except Exception as e:  # noqa: BLE001 - no torch, a broken driver
        return f"PyTorch could not query the GPU ({e})"


def torch_device() -> Optional[str]:
    """The device for a sentence-transformers model, or None for the library's
    own choice (Apple's MPS, or the CPU, when there is no CUDA GPU)."""
    choice = setting()
    if choice in ("cpu", "directml"):
        # PyTorch has no DirectML backend here: the CPU, not a CUDA card the
        # operator chose not to use.
        return "cpu"
    problem = _torch_cuda_problem()
    if problem is None:
        return "cuda"
    if choice == "cuda" or "kernels" in problem:
        _warn_once("torch-cuda", f"sentence-transformers models run on the CPU: {problem}.")
        return "cpu"
    return None


def torch_model_device(model: Any) -> str:
    device = getattr(model, "device", None)
    return getattr(device, "type", None) or str(device or "unknown")


# ── Whisper (CTranslate2) ───────────────────────────────────────────────────

# Best first. float16 needs a GPU from 2017 on (Volta, compute capability
# 7.0); older ones take int8. CTranslate2 says which the GPU can do.
_CUDA_COMPUTE_TYPES = ("float16", "int8_float16", "int8", "int8_float32", "float32")


def _ctranslate2_cuda_devices() -> int:
    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count())
    except Exception:  # noqa: BLE001 - not installed, or no CUDA in this build
        return 0


@functools.lru_cache(maxsize=1)
def _cublas_loadable() -> bool:
    """Whether cuBLAS 12, which CTranslate2 opens at its first GPU run, loads.

    The PyPI CTranslate2 wheel is built with CUDA and sees the GPU even where
    no CUDA library is installed (the default image on a GPU host), and then
    fails on the first recording. Asked once, after the pip-installed CUDA
    libraries are loaded where there are any.
    """
    import ctypes
    import os

    prepare_cuda_libraries()
    try:
        ctypes.CDLL("cublas64_12.dll" if os.name == "nt" else "libcublas.so.12")
        return True
    except OSError:
        return False


def cuda_devices() -> Optional[int]:
    """CUDA GPUs this process can reach, or None when nothing installed can
    count them (CTranslate2 is the cheap counter; onnxruntime has none)."""
    if find_spec("ctranslate2") is None:
        return None
    return _ctranslate2_cuda_devices()


def whisper_plan(device: str = "auto", compute_type: str = "auto") -> Tuple[str, str]:
    """(device, compute_type) for Whisper from WHISPER_DEVICE and
    WHISPER_COMPUTE_TYPE, resolving "auto" (and an empty value) against
    COMPUTE_DEVICE and the GPU CTranslate2 can see."""
    device = (device or "auto").strip().lower()
    compute_type = (compute_type or "auto").strip().lower()
    if device == "auto":
        device = ("cuda" if setting() in ("auto", "cuda") and _ctranslate2_cuda_devices() > 0
                  and _cublas_loadable() else "cpu")
    elif device == "cuda" and _ctranslate2_cuda_devices() == 0:
        _warn_once("whisper-cuda", "WHISPER_DEVICE=cuda, but CTranslate2 sees no CUDA GPU; "
                                   "recordings are transcribed on the CPU.")
        device = "cpu"
    if compute_type in ("auto", "default"):
        compute_type = "int8"
        if device == "cuda":
            try:
                import ctranslate2

                supported = set(ctranslate2.get_supported_compute_types("cuda"))
                compute_type = next((t for t in _CUDA_COMPUTE_TYPES if t in supported), "float32")
            except Exception:  # noqa: BLE001
                compute_type = "float32"
    return device, compute_type


def looks_like_gpu_failure(error: BaseException) -> bool:
    """Whether an error from a model run is the GPU's (a missing CUDA library,
    no memory left on the card) rather than the input's."""
    text = str(error).lower()
    return any(word in text for word in ("cuda", "cublas", "cudnn", "libcu", "nvrtc", "gpu"))


def helper_needs_gpu_room(kind: str) -> bool:
    """Whether an extraction helper of this kind will start a CUDA context.

    On native Linux a CUDA context reserves address space by the tens of GB
    and never touches it, so under the helper's address-space cap
    (services/extract_sandbox.py) the GPU would not start. Such a helper
    opens the context before the cap (``open_gpu_context``), so the
    reservation is part of its baseline and the cap still bounds the file.
    """
    if setting() == "cpu":
        return False
    if kind == "audio":
        from config import settings

        return whisper_plan(settings.whisper_device, settings.whisper_compute_type)[0] == "cuda"
    if kind == "ocr":
        torch = sys.modules.get("torch")  # imported by the Docling preload, when Docling is here
        try:
            return bool(torch is not None and "docling" in sys.modules and torch.cuda.is_available())
        except Exception:  # noqa: BLE001
            return False
    return False


def open_gpu_context(kind: str) -> None:
    """Start the GPU in an extraction helper before its memory cap is set.

    audio: loads the configured Whisper model on the GPU, the instance the
    helper's transcriptions then reuse. ocr: one small PyTorch allocation.
    Best effort: anything that fails here is tried again by the task itself,
    which falls back to the CPU.
    """
    try:
        if kind == "audio":
            from config import settings
            from services.audio_transcriber import get_transcriber

            get_transcriber(settings.whisper_model, settings.whisper_device,
                            settings.whisper_compute_type)._ensure_loaded()
        elif kind == "ocr":
            import torch

            torch.zeros(1, device="cuda")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Could not start the GPU in the {kind} helper before its memory cap: {e}")


# ── Reporting ───────────────────────────────────────────────────────────────

def note(component: str, device: str) -> None:
    """Record where a model loaded, for ``status()``."""
    with _in_use_lock:
        _in_use[component] = device
    if device in ("cuda", "directml"):
        logger.info(f"{component} runs on the GPU ({device})")


def forget(component: str) -> None:
    with _in_use_lock:
        _in_use.pop(component, None)


def in_use() -> Dict[str, str]:
    with _in_use_lock:
        return dict(_in_use)


def _whisper_report() -> Optional[Dict[str, str]]:
    from config import settings

    if not getattr(settings, "enable_transcription", True) or find_spec("faster_whisper") is None:
        return None
    device, compute_type = whisper_plan(settings.whisper_device, settings.whisper_compute_type)
    return {"device": device, "compute_type": compute_type}


def status() -> Dict[str, Any]:
    """Where the models run and could run, for /health, readiness and MCP.

    Names hardware and package versions only: no paths, no addresses.
    """
    gpu_provider = onnx_gpu_provider()
    planned = _PROVIDER_NAMES.get(gpu_provider, "cpu") if gpu_provider else "cpu"
    loaded = in_use()
    report: Dict[str, Any] = {
        "setting": setting(),
        "gpus": list(nvidia_gpus()),
        "onnxruntime": onnxruntime_package(),
        "onnx_providers": [p for p in onnx_available_providers() if p != "AzureExecutionProvider"],
        # What a model loading now would ask for, and what each loaded one got.
        "planned": planned,
        "embedding": loaded.get("embedding"),
        "reranker": loaded.get("reranker"),
        "transcription": _whisper_report(),
    }
    return report


def gpu_unused_reason(report: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Why a GPU that is here goes unused, in a sentence, or None.

    None when there is no NVIDIA GPU to see, when COMPUTE_DEVICE=cpu says not
    to, or when the models are on it.
    """
    report = report or status()
    if report["setting"] == "cpu" or not report["gpus"]:
        return None
    gpu = report["gpus"][0]
    if report["planned"] == "cpu":
        return (f"This server has a GPU ({gpu}), but the installed "
                f"{report['onnxruntime'] or 'onnxruntime'} has no GPU support, so the search model "
                "and reranker run on the CPU.")
    fell_back = [name for name in ("embedding", "reranker") if report.get(name) == "cpu"]
    if fell_back:
        return (f"The {' and '.join(fell_back)} asked for the GPU ({gpu}) but loaded on the CPU: "
                "onnxruntime could not load the CUDA or cuDNN libraries. The server log names the one missing.")
    return None


# ── Cross-platform hardware profile (GPU, VRAM, RAM, CPU, disk) ─────────────
# Used by Settings -> System & Hardware and by Local Models (llama.cpp) to
# select the optimal inference backend and rate GGUF models against this
# machine's actual memory and compute capabilities.

def _in_container() -> bool:
    import os
    from pathlib import Path

    if Path("/.dockerenv").exists() or Path("/run/.containerenv").exists():
        return True
    try:
        cgroup = Path("/proc/1/cgroup").read_text(encoding="utf-8", errors="ignore")
        return any(tok in cgroup for tok in ("docker", "kubepods", "containerd", "podman", "lxc"))
    except OSError:
        return bool(os.environ.get("container"))


def _cpu_info() -> Tuple[str, int]:
    import os
    import platform
    from pathlib import Path

    cores = os.cpu_count() or 1
    name = platform.processor() or ""
    if sys.platform == "darwin":
        try:
            out = subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                capture_output=True, text=True, timeout=3,
            )
            if out.returncode == 0 and out.stdout.strip():
                name = out.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    elif sys.platform.startswith("linux") and not name:
        try:
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.lower().startswith("model name"):
                    _, _, val = line.partition(":")
                    if val.strip():
                        name = val.strip()
                        break
        except OSError:
            pass
    return (name or platform.machine() or "CPU", cores)


def _memory_info_mb() -> Tuple[int, int]:
    """Return (ram_total_mb, ram_available_mb). Falls back to (0, 0) if unknown."""
    from pathlib import Path

    if sys.platform.startswith("linux"):
        try:
            values: Dict[str, int] = {}
            for line in Path("/proc/meminfo").read_text(encoding="utf-8", errors="ignore").splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    values[parts[0].rstrip(":")] = int(parts[1])  # kB
            total_kb = values.get("MemTotal", 0)
            avail_kb = values.get("MemAvailable", values.get("MemFree", 0))
            return total_kb // 1024, avail_kb // 1024
        except OSError:
            return 0, 0
    if sys.platform == "darwin":
        total_mb = 0
        avail_mb = 0
        try:
            out = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=3)
            if out.returncode == 0 and out.stdout.strip().isdigit():
                total_mb = int(out.stdout.strip()) // (1024 * 1024)
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=3)
            if out.returncode == 0:
                page_size = 4096
                pages_free = 0
                for line in out.stdout.splitlines():
                    if "page size of" in line:
                        for tok in line.split():
                            if tok.isdigit():
                                page_size = int(tok)
                                break
                    elif line.startswith(("Pages free:", "Pages inactive:", "Pages speculative:")):
                        num = line.split(":", 1)[1].strip().rstrip(".")
                        if num.isdigit():
                            pages_free += int(num)
                avail_mb = (pages_free * page_size) // (1024 * 1024)
        except (OSError, subprocess.SubprocessError):
            pass
        return total_mb, avail_mb or int(total_mb * 0.7)
    if sys.platform == "win32":
        try:
            import ctypes

            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return int(stat.ullTotalPhys // (1024 * 1024)), int(stat.ullAvailPhys // (1024 * 1024))
        except Exception:  # noqa: BLE001
            return 0, 0
    return 0, 0


def _disk_info_mb() -> Tuple[int, int]:
    """Return (disk_total_mb, disk_free_mb) for DATA_DIR."""
    try:
        from config import settings

        target = settings.data_dir
        target.mkdir(parents=True, exist_ok=True)
        usage = shutil.disk_usage(target)
        return int(usage.total // (1024 * 1024)), int(usage.free // (1024 * 1024))
    except Exception:  # noqa: BLE001
        return 0, 0


def _detect_nvidia_devices() -> List[Dict[str, Any]]:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return []
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,memory.total,memory.free,driver_version,compute_cap",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    devices: List[Dict[str, Any]] = []
    for line in out.stdout.splitlines():
        if not line.strip():
            continue
        parts = [p.strip() for p in line.split(",")]
        name = parts[0] if parts else "NVIDIA GPU"
        total_mb = int(float(parts[1])) if len(parts) > 1 and _is_number(parts[1]) else 0
        free_mb = int(float(parts[2])) if len(parts) > 2 and _is_number(parts[2]) else total_mb
        driver = parts[3] if len(parts) > 3 and parts[3] and parts[3] != "[N/A]" else None
        cap = parts[4] if len(parts) > 4 and parts[4] and parts[4] != "[N/A]" else None
        devices.append({
            "name": name,
            "vendor": "nvidia",
            "backend": "cuda",
            "vram_total_mb": total_mb,
            "vram_free_mb": free_mb,
            "unified_memory": False,
            "driver_version": driver,
            "compute_capability": cap,
        })
    return devices


def _is_number(text: str) -> bool:
    try:
        float(text)
        return True
    except (TypeError, ValueError):
        return False


def _detect_apple_silicon(ram_total_mb: int, ram_available_mb: int) -> List[Dict[str, Any]]:
    import platform

    if sys.platform != "darwin" or platform.machine().lower() not in ("arm64", "aarch64"):
        return []
    cpu_name, _ = _cpu_info()
    # macOS Metal allows ~75% of unified memory for GPU allocations by default.
    vram_total = int(ram_total_mb * 0.75) if ram_total_mb else 0
    vram_free = min(vram_total, int(ram_available_mb * 0.85)) if ram_available_mb else vram_total
    return [{
        "name": f"{cpu_name} (Metal)" if "Apple" in cpu_name else "Apple Silicon GPU (Metal)",
        "vendor": "apple",
        "backend": "metal",
        "vram_total_mb": vram_total,
        "vram_free_mb": vram_free,
        "unified_memory": True,
        "driver_version": None,
        "compute_capability": None,
    }]


def _detect_linux_drm_devices() -> List[Dict[str, Any]]:
    """Detect AMD (ROCm/Vulkan) or Intel (Vulkan) GPUs from Linux sysfs."""
    from pathlib import Path

    if not sys.platform.startswith("linux"):
        return []
    drm = Path("/sys/class/drm")
    if not drm.exists():
        return []
    devices: List[Dict[str, Any]] = []
    has_kfd = Path("/dev/kfd").exists()
    for card in sorted(drm.glob("card[0-9]*")):
        if "-" in card.name:
            continue
        dev_dir = card / "device"
        vendor_file = dev_dir / "vendor"
        if not vendor_file.exists():
            continue
        try:
            vendor_hex = vendor_file.read_text(encoding="utf-8").strip().lower()
        except OSError:
            continue
        if vendor_hex == "0x1002":  # AMD
            total_mb = 0
            used_mb = 0
            try:
                total_mb = int((dev_dir / "mem_info_vram_total").read_text().strip()) // (1024 * 1024)
                used_mb = int((dev_dir / "mem_info_vram_used").read_text().strip()) // (1024 * 1024)
            except (OSError, ValueError):
                pass
            name = "AMD Radeon GPU"
            try:
                prod = (dev_dir / "product_name").read_text(encoding="utf-8").strip()
                if prod:
                    name = prod
            except OSError:
                pass
            devices.append({
                "name": name,
                "vendor": "amd",
                "backend": "rocm" if has_kfd else "vulkan",
                "vram_total_mb": total_mb,
                "vram_free_mb": max(0, total_mb - used_mb) if total_mb else 0,
                "unified_memory": False,
                "driver_version": None,
                "compute_capability": None,
            })
        elif vendor_hex == "0x8086":  # Intel
            devices.append({
                "name": "Intel GPU",
                "vendor": "intel",
                "backend": "vulkan",
                "vram_total_mb": 0,
                "vram_free_mb": 0,
                "unified_memory": True,
                "driver_version": None,
                "compute_capability": None,
            })
    return devices


def _detect_windows_wmi_devices() -> List[Dict[str, Any]]:
    """Fallback GPU detection on Windows when nvidia-smi is unavailable."""
    if sys.platform != "win32":
        return []
    ps = shutil.which("powershell") or shutil.which("pwsh")
    if not ps:
        return []
    try:
        out = subprocess.run(
            [ps, "-NoProfile", "-Command",
             "Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM | ConvertTo-Json -Compress"],
            capture_output=True, text=True, timeout=5,
        )
        if out.returncode != 0 or not out.stdout.strip():
            return []
        import json as _json

        parsed = _json.loads(out.stdout)
        items = parsed if isinstance(parsed, list) else [parsed]
        devices: List[Dict[str, Any]] = []
        for item in items:
            name = str(item.get("Name") or "").strip()
            if not name or "microsoft basic" in name.lower():
                continue
            ram_bytes = int(item.get("AdapterRAM") or 0)
            vram_mb = ram_bytes // (1024 * 1024) if ram_bytes > 0 else 0
            low = name.lower()
            vendor = "nvidia" if "nvidia" in low else ("amd" if ("amd" in low or "radeon" in low) else ("intel" if "intel" in low else "other"))
            backend = "cuda" if vendor == "nvidia" else "vulkan"
            devices.append({
                "name": name,
                "vendor": vendor,
                "backend": backend,
                "vram_total_mb": vram_mb,
                "vram_free_mb": vram_mb,
                "unified_memory": vendor == "intel",
                "driver_version": None,
                "compute_capability": None,
            })
        return devices
    except Exception:  # noqa: BLE001
        return []


def gpu_devices() -> List[Dict[str, Any]]:
    """Structured list of GPUs visible to this process across platforms."""
    nvidia = _detect_nvidia_devices()
    if nvidia:
        return nvidia
    ram_total, ram_avail = _memory_info_mb()
    apple = _detect_apple_silicon(ram_total, ram_avail)
    if apple:
        return apple
    drm = _detect_linux_drm_devices()
    if drm:
        return drm
    return _detect_windows_wmi_devices()


def _recommended_llama_backend(gpus: Sequence[Dict[str, Any]]) -> str:
    if setting() == "cpu":
        return "cpu"
    for g in gpus:
        if g.get("vendor") == "nvidia":
            return "cuda"
    for g in gpus:
        if g.get("vendor") == "apple":
            return "metal"
    for g in gpus:
        if g.get("backend") == "rocm":
            return "rocm"
    for g in gpus:
        if g.get("backend") == "vulkan" and (g.get("vram_total_mb", 0) >= 2048 or g.get("vendor") == "amd"):
            return "vulkan"
    return "cpu"


def _format_gb(mb: int) -> str:
    if mb <= 0:
        return "0 GB"
    gb = mb / 1024.0
    return f"{gb:.0f} GB" if gb >= 10 else f"{gb:.1f} GB"


def hardware_profile() -> Dict[str, Any]:
    """Full hardware & acceleration summary for UI and local-model sizing."""
    import platform

    cpu_name, cpu_cores = _cpu_info()
    ram_total_mb, ram_available_mb = _memory_info_mb()
    disk_total_mb, disk_free_mb = _disk_info_mb()
    gpus = gpu_devices()
    backend = _recommended_llama_backend(gpus)
    unified = any(g.get("unified_memory") for g in gpus) and any(g.get("vendor") == "apple" for g in gpus)
    vram_total_mb = sum(int(g.get("vram_total_mb") or 0) for g in gpus)
    vram_free_mb = sum(int(g.get("vram_free_mb") or 0) for g in gpus)

    os_name = "darwin" if sys.platform == "darwin" else ("windows" if sys.platform == "win32" else "linux")
    machine = platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else ("x86_64" if machine in ("x86_64", "amd64") else machine)

    if gpus:
        primary = gpus[0]
        if primary.get("unified_memory") and primary.get("vendor") == "apple":
            summary = f"{primary['name']} · {_format_gb(ram_total_mb)} unified memory"
        else:
            count_prefix = f"{len(gpus)}× " if len(gpus) > 1 else ""
            vram_part = f" ({_format_gb(vram_total_mb)} VRAM)" if vram_total_mb > 0 else ""
            ram_part = f" · {_format_gb(ram_total_mb)} RAM" if ram_total_mb > 0 else ""
            summary = f"{count_prefix}{primary['name']}{vram_part}{ram_part}"
    else:
        ram_part = f" · {_format_gb(ram_total_mb)} RAM" if ram_total_mb > 0 else ""
        summary = f"CPU ({cpu_cores} cores){ram_part}"

    return {
        "os": os_name,
        "arch": arch,
        "in_container": _in_container(),
        "cpu_name": cpu_name,
        "cpu_cores": cpu_cores,
        "ram_total_mb": ram_total_mb,
        "ram_available_mb": ram_available_mb,
        "disk_total_mb": disk_total_mb,
        "disk_free_mb": disk_free_mb,
        "gpus": gpus,
        "vram_total_mb": vram_total_mb,
        "vram_free_mb": vram_free_mb,
        "unified_memory": unified,
        "recommended_llama_backend": backend,
        "summary": summary,
        "compute": status(),
    }


def reset_caches() -> None:
    """Clear cached hardware probes (e.g. after changing COMPUTE_DEVICE)."""
    onnx_available_providers.cache_clear()
    nvidia_gpus.cache_clear()
    _cublas_loadable.cache_clear()
    _warned.clear()

