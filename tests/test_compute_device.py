"""Where Clio's own models run (services/compute_device.py): the GPU when the
install can drive one, the CPU otherwise, and never a failed start because of
a GPU.

Runs without a GPU: onnxruntime's providers, CTranslate2 and the models are
stand-ins. scripts/gpu_check.py checks the real thing on a machine with one.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from config import settings
from services import audio_transcriber, compute_device


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(settings, "compute_device", "auto", raising=False)
    monkeypatch.setattr(compute_device, "_in_use", {})
    monkeypatch.setattr(compute_device, "_warned", set())
    monkeypatch.setattr(compute_device, "prepare_cuda_libraries", lambda: None)


def _providers(monkeypatch, *names):
    monkeypatch.setattr(compute_device, "onnx_available_providers", lambda: tuple(names))


def _gpus(monkeypatch, *names):
    monkeypatch.setattr(compute_device, "nvidia_gpus", lambda: tuple(names))


def _cuda_whisper(monkeypatch, devices=1, types=("float32", "int8", "int8_float32", "float16"), cublas=True):
    fake = SimpleNamespace(get_cuda_device_count=lambda: devices,
                           get_supported_compute_types=lambda device: set(types))
    monkeypatch.setitem(sys.modules, "ctranslate2", fake)
    monkeypatch.setattr(compute_device, "_cublas_loadable", lambda: cublas)


def _names(providers):
    return [p[0] if isinstance(p, tuple) else p for p in providers]


# ── Choosing the onnxruntime execution provider ─────────────────────────────

def test_auto_uses_cuda_when_onnxruntime_has_it_and_keeps_the_cpu_behind_it(monkeypatch):
    _providers(monkeypatch, "TensorrtExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider")

    providers = compute_device.onnx_providers()

    assert _names(providers) == ["CUDAExecutionProvider", "CPUExecutionProvider"]
    # A shared GPU: the memory pool grows by what is asked for.
    assert providers[0][1]["arena_extend_strategy"] == "kSameAsRequested"


def test_auto_uses_directml_when_that_is_the_build_installed(monkeypatch):
    _providers(monkeypatch, "DmlExecutionProvider", "CPUExecutionProvider")

    assert _names(compute_device.onnx_providers()) == ["DmlExecutionProvider", "CPUExecutionProvider"]


def test_the_default_cpu_build_runs_on_the_cpu(monkeypatch):
    _providers(monkeypatch, "AzureExecutionProvider", "CPUExecutionProvider")

    assert compute_device.onnx_providers() == ["CPUExecutionProvider"]


def test_compute_device_cpu_keeps_a_gpu_build_off_the_gpu(monkeypatch):
    _providers(monkeypatch, "CUDAExecutionProvider", "CPUExecutionProvider")
    monkeypatch.setattr(settings, "compute_device", "cpu")

    assert compute_device.onnx_providers() == ["CPUExecutionProvider"]


def test_asking_for_a_gpu_the_build_lacks_falls_back_with_a_warning(monkeypatch, caplog):
    _providers(monkeypatch, "CPUExecutionProvider")
    monkeypatch.setattr(settings, "compute_device", "cuda")

    with caplog.at_level("WARNING"):
        assert compute_device.onnx_providers() == ["CPUExecutionProvider"]
        compute_device.onnx_providers()

    warnings = [r.message for r in caplog.records if "COMPUTE_DEVICE=cuda" in r.message]
    assert len(warnings) == 1 and "onnxruntime-gpu" in warnings[0]


def test_an_unknown_setting_reads_as_auto(monkeypatch):
    monkeypatch.setattr(settings, "compute_device", "tpu")
    assert compute_device.setting() == "auto"


def test_session_device_reads_what_the_session_got_not_what_was_asked():
    session = SimpleNamespace(get_providers=lambda: ["CPUExecutionProvider"])
    # fastembed: TextEmbedding.model (the model class) .model (the session).
    assert compute_device.session_device(SimpleNamespace(model=SimpleNamespace(model=session))) == "cpu"
    cuda = SimpleNamespace(get_providers=lambda: ["CUDAExecutionProvider", "CPUExecutionProvider"])
    assert compute_device.session_device(SimpleNamespace(model=SimpleNamespace(model=cuda))) == "cuda"
    assert compute_device.session_device(SimpleNamespace()) == "unknown"


# ── Loading a model: a GPU problem costs speed, not the model ────────────────

def test_a_gpu_session_that_raises_is_opened_again_on_the_cpu(monkeypatch, caplog):
    from services.embedder import _open_onnx

    _providers(monkeypatch, "DmlExecutionProvider", "CPUExecutionProvider")
    asked = []

    def build(providers):
        asked.append(_names(providers))
        if compute_device.uses_gpu(providers):
            raise RuntimeError("the driver refused the device")
        return SimpleNamespace(model=SimpleNamespace(get_providers=lambda: ["CPUExecutionProvider"]))

    with caplog.at_level("WARNING"):
        _open_onnx(build, "embedding")

    assert asked == [["DmlExecutionProvider", "CPUExecutionProvider"], ["CPUExecutionProvider"]]
    assert compute_device.in_use() == {"embedding": "cpu"}
    assert any("could not load on the GPU" in r.message for r in caplog.records)


def test_a_cpu_session_that_raises_is_not_retried(monkeypatch):
    from services.embedder import _open_onnx

    _providers(monkeypatch, "CPUExecutionProvider")
    calls = []

    def build(providers):
        calls.append(providers)
        raise RuntimeError("corrupt model file")

    with pytest.raises(RuntimeError, match="corrupt"):
        _open_onnx(build, "reranker")
    assert len(calls) == 1


def test_the_embedding_service_asks_fastembed_for_the_chosen_device(monkeypatch, tmp_path):
    pytest.importorskip("fastembed")
    import fastembed

    from services import embedder

    _providers(monkeypatch, "CUDAExecutionProvider", "CPUExecutionProvider")
    seen = {}

    class StandIn:
        def __init__(self, model_name, cache_dir=None, providers=None, **_):
            seen["providers"] = providers
            self.model = SimpleNamespace(model=SimpleNamespace(get_providers=lambda: ["CUDAExecutionProvider"]))

    monkeypatch.setattr(fastembed, "TextEmbedding", StandIn)
    monkeypatch.setattr(embedder, "fastembed_model_cached", lambda name, cache: True)
    monkeypatch.setattr(embedder, "_fastembed_catalog",
                        lambda: {"sentence-transformers/all-MiniLM-L6-v2": {"dim": 384}})

    service = embedder.FastEmbedService("all-MiniLM-L6-v2", cache_dir=tmp_path)

    assert _names(seen["providers"]) == ["CUDAExecutionProvider", "CPUExecutionProvider"]
    assert service.device == "cuda"
    assert compute_device.in_use()["embedding"] == "cuda"


def test_a_reranker_prefetch_never_takes_gpu_memory(monkeypatch, tmp_path):
    pytest.importorskip("fastembed")
    from fastembed.rerank import cross_encoder

    from services import reranker

    seen = {}

    class StandIn:
        def __init__(self, model_name, cache_dir=None, providers=None, **_):
            seen["providers"] = providers

    monkeypatch.setattr(cross_encoder, "TextCrossEncoder", StandIn)
    monkeypatch.setattr(reranker, "resolve_backend", lambda name, backend=None: "fastembed")
    monkeypatch.setattr(reranker, "fastembed_reranker_id", lambda name: "Xenova/ms-marco-MiniLM-L-6-v2")
    monkeypatch.setenv("CLIO_MODEL_BAKE_DIR", str(tmp_path))

    reranker.prefetch("cross-encoder/ms-marco-MiniLM-L-6-v2")

    assert seen["providers"] == ["CPUExecutionProvider"]


# ── PyTorch (sentence-transformers) ─────────────────────────────────────────

def test_pytorch_follows_the_setting(monkeypatch):
    monkeypatch.setattr(compute_device, "_torch_cuda_problem", lambda: None)
    assert compute_device.torch_device() == "cuda"

    monkeypatch.setattr(settings, "compute_device", "cpu")
    assert compute_device.torch_device() == "cpu"
    monkeypatch.setattr(settings, "compute_device", "directml")
    assert compute_device.torch_device() == "cpu"


def test_pytorch_without_kernels_for_the_card_stays_on_the_cpu(monkeypatch):
    # sentence-transformers would pick CUDA by itself and fail on every call.
    monkeypatch.setattr(compute_device, "_torch_cuda_problem",
                        lambda: "this PyTorch has no kernels for GeForce GTX 1060 (sm_61; built for sm_70)")
    assert compute_device.torch_device() == "cpu"


def test_pytorch_without_a_gpu_is_left_to_choose_for_itself(monkeypatch):
    # None: Apple's MPS on a Mac, the CPU elsewhere.
    monkeypatch.setattr(compute_device, "_torch_cuda_problem", lambda: "this PyTorch cannot reach a CUDA GPU")
    assert compute_device.torch_device() is None
    monkeypatch.setattr(settings, "compute_device", "cuda")
    assert compute_device.torch_device() == "cpu"


def test_the_arch_check_accepts_exact_kernels_and_earlier_ptx(monkeypatch):
    def fake_torch(capability, arches):
        cuda = SimpleNamespace(is_available=lambda: True, get_device_capability=lambda i: capability,
                               get_arch_list=lambda: arches, get_device_name=lambda i: "Some GPU")
        monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=cuda))

    fake_torch((8, 6), ["sm_75", "sm_80", "sm_86", "sm_90"])
    assert compute_device._torch_cuda_problem() is None
    fake_torch((12, 0), ["sm_80", "sm_90", "compute_90"])
    assert compute_device._torch_cuda_problem() is None
    fake_torch((6, 1), ["sm_70", "sm_75", "sm_80"])
    assert "no kernels" in compute_device._torch_cuda_problem()


# ── Whisper ─────────────────────────────────────────────────────────────────

def test_whisper_auto_takes_the_gpu_and_its_best_compute_type(monkeypatch):
    _cuda_whisper(monkeypatch)
    assert compute_device.whisper_plan("auto", "auto") == ("cuda", "float16")

    # A 2016 card: no float16 in CTranslate2's list, so int8.
    _cuda_whisper(monkeypatch, types=("float32", "int8", "int8_float32"))
    assert compute_device.whisper_plan("auto", "auto") == ("cuda", "int8")


def test_whisper_auto_without_a_gpu_is_what_it_always_was(monkeypatch):
    _cuda_whisper(monkeypatch, devices=0)
    assert compute_device.whisper_plan("auto", "auto") == ("cpu", "int8")
    assert compute_device.whisper_plan("", "") == ("cpu", "int8")


def test_whisper_respects_compute_device_cpu_and_explicit_choices(monkeypatch):
    _cuda_whisper(monkeypatch)
    assert compute_device.whisper_plan("cpu", "float32") == ("cpu", "float32")
    assert compute_device.whisper_plan("cuda", "int8_float16") == ("cuda", "int8_float16")
    monkeypatch.setattr(settings, "compute_device", "cpu")
    assert compute_device.whisper_plan("auto", "auto") == ("cpu", "int8")
    # DirectML has no Whisper backend.
    monkeypatch.setattr(settings, "compute_device", "directml")
    assert compute_device.whisper_plan("auto", "auto") == ("cpu", "int8")


def test_whisper_auto_stays_on_the_cpu_where_cublas_is_missing(monkeypatch):
    # The default image on a GPU host: CTranslate2 sees the GPU, but the
    # first recording would fail for want of cuBLAS.
    _cuda_whisper(monkeypatch, cublas=False)
    assert compute_device.whisper_plan("auto", "auto") == ("cpu", "int8")


def test_whisper_cuda_without_a_gpu_falls_back(monkeypatch):
    _cuda_whisper(monkeypatch, devices=0)
    assert compute_device.whisper_plan("cuda", "auto") == ("cpu", "int8")


def test_a_gpu_failure_mid_recording_finishes_it_on_the_cpu(monkeypatch, caplog):
    _cuda_whisper(monkeypatch)
    loads = []

    def whisper_model(size, device=None, compute_type=None, **_):
        loads.append((device, compute_type))

        def transcribe(audio, **kwargs):
            if device == "cuda":
                raise RuntimeError("Library libcublas.so.12 is not found or cannot be loaded")
            return iter([SimpleNamespace(start=0.0, end=1.0, text=" Hello. ")]), SimpleNamespace(language="en")

        return SimpleNamespace(transcribe=transcribe)

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=whisper_model))
    np = pytest.importorskip("numpy")
    transcriber = audio_transcriber.AudioTranscriber()
    monkeypatch.setattr(transcriber, "_decode", lambda path: np.zeros(16000, dtype=np.float32))

    with caplog.at_level("WARNING"):
        result = transcriber.transcribe(Path("standup.mp3"))

    assert result.text == "Hello."
    assert loads == [("cuda", "float16"), ("cpu", "int8")]
    assert (transcriber.device, transcriber.compute_type) == ("cpu", "int8")
    assert any("transcribed on the CPU" in r.message for r in caplog.records)


def test_an_error_that_is_not_the_gpus_is_not_retried(monkeypatch):
    _cuda_whisper(monkeypatch)

    def whisper_model(size, **_):
        def transcribe(audio, **kwargs):
            raise RuntimeError("Invalid data found when processing input")
        return SimpleNamespace(transcribe=transcribe)

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=whisper_model))
    np = pytest.importorskip("numpy")
    transcriber = audio_transcriber.AudioTranscriber()
    monkeypatch.setattr(transcriber, "_decode", lambda path: np.zeros(16000, dtype=np.float32))

    with pytest.raises(RuntimeError, match="Invalid data"):
        transcriber.transcribe(Path("broken.mp3"))
    assert transcriber.device == "cuda"


def test_get_transcriber_matches_on_the_settings_not_the_resolved_device(monkeypatch):
    _cuda_whisper(monkeypatch)
    monkeypatch.setattr(audio_transcriber, "_transcriber_instance", None)

    first = audio_transcriber.get_transcriber("base", "auto", "auto")

    assert first.device == "cuda"
    assert audio_transcriber.get_transcriber("base", "auto", "auto") is first
    assert audio_transcriber.get_transcriber("base", "cpu", "int8") is not first


def test_only_a_helper_that_will_use_the_gpu_opens_it_before_its_cap(monkeypatch):
    monkeypatch.setattr(settings, "whisper_device", "auto")
    monkeypatch.setattr(settings, "whisper_compute_type", "auto")
    _cuda_whisper(monkeypatch)
    assert compute_device.helper_needs_gpu_room("audio")
    assert not compute_device.helper_needs_gpu_room("parse")

    _cuda_whisper(monkeypatch, devices=0)
    assert not compute_device.helper_needs_gpu_room("audio")

    _cuda_whisper(monkeypatch)
    monkeypatch.setattr(settings, "compute_device", "cpu")
    assert not compute_device.helper_needs_gpu_room("audio")


def test_opening_the_gpu_in_the_audio_helper_loads_the_model_it_will_use(monkeypatch):
    monkeypatch.setattr(settings, "whisper_model", "small")
    monkeypatch.setattr(settings, "whisper_device", "auto")
    monkeypatch.setattr(settings, "whisper_compute_type", "auto")
    loaded = []
    monkeypatch.setattr(audio_transcriber, "get_transcriber",
                        lambda *args: SimpleNamespace(_ensure_loaded=lambda: loaded.append(args)))

    compute_device.open_gpu_context("audio")

    assert loaded == [("small", "auto", "auto")]


def test_a_gpu_that_will_not_open_in_the_helper_is_left_to_the_task(monkeypatch, caplog):
    def broken(*args):
        raise RuntimeError("CUDA driver version is insufficient")

    monkeypatch.setattr(audio_transcriber, "get_transcriber", broken)
    with caplog.at_level("WARNING"):
        compute_device.open_gpu_context("audio")  # does not raise
    assert any("before its memory cap" in r.message for r in caplog.records)


# ── Reporting ───────────────────────────────────────────────────────────────

def _check(monkeypatch):
    from services import readiness

    monkeypatch.setattr(compute_device, "_whisper_report", lambda: None)
    return readiness._compute_check()


def test_readiness_warns_when_a_gpu_is_here_but_the_install_cannot_use_it(monkeypatch):
    _providers(monkeypatch, "CPUExecutionProvider")
    _gpus(monkeypatch, "NVIDIA L4 (23034 MiB)")
    monkeypatch.setattr(compute_device, "onnxruntime_package", lambda: "onnxruntime 1.32.0")

    check = _check(monkeypatch)

    assert check["status"] == "warn"
    assert "NVIDIA L4" in check["detail"] and "onnxruntime 1.32.0" in check["detail"]
    assert "onnxruntime-gpu" in check["fix"]


def test_readiness_passes_when_the_models_are_on_the_gpu(monkeypatch):
    _providers(monkeypatch, "CUDAExecutionProvider", "CPUExecutionProvider")
    _gpus(monkeypatch, "NVIDIA L4 (23034 MiB)")
    compute_device.note("embedding", "cuda")

    check = _check(monkeypatch)

    assert check["status"] == "pass"
    assert "NVIDIA L4" in check["detail"] and "embedding on cuda" in check["detail"]


def test_readiness_says_so_when_a_gpu_model_quietly_landed_on_the_cpu(monkeypatch):
    _providers(monkeypatch, "CUDAExecutionProvider", "CPUExecutionProvider")
    _gpus(monkeypatch, "NVIDIA L4 (23034 MiB)")
    compute_device.note("embedding", "cpu")

    check = _check(monkeypatch)

    assert check["status"] == "warn" and "cuDNN" in check["detail"]


def test_readiness_passes_for_auto_gpu_capable_image_on_cpu_host_and_warns_if_cuda_forced(monkeypatch):
    _providers(monkeypatch, "CUDAExecutionProvider", "CPUExecutionProvider")
    _gpus(monkeypatch)
    compute_device.note("embedding", "cpu")

    # Standard images now include CUDA by default, so auto on a CPU host is PASS.
    check_auto = _check(monkeypatch)
    assert check_auto["status"] == "pass" and "no GPU is attached" in check_auto["detail"]

    # Explicit COMPUTE_DEVICE=cuda with no GPU attached warns with actionable fix.
    monkeypatch.setattr(settings, "compute_device", "cuda")
    check_cuda = _check(monkeypatch)
    assert check_cuda["status"] == "warn" and "--gpus all" in check_cuda["fix"]


def test_readiness_before_any_model_loads_says_will_not_does(monkeypatch):
    _providers(monkeypatch, "CUDAExecutionProvider", "CPUExecutionProvider")
    _gpus(monkeypatch)
    monkeypatch.setattr(compute_device, "cuda_devices", lambda: 1)

    check = _check(monkeypatch)

    assert check["status"] == "pass" and "will load on the GPU" in check["detail"]

    # Standard GPU-capable image on a CPU-only host: PASS in auto, WARN if cuda forced.
    monkeypatch.setattr(compute_device, "cuda_devices", lambda: 0)
    assert _check(monkeypatch)["status"] == "pass"
    monkeypatch.setattr(settings, "compute_device", "cuda")
    assert _check(monkeypatch)["status"] == "warn"


def test_readiness_passes_on_a_machine_with_no_gpu(monkeypatch):
    _providers(monkeypatch, "CPUExecutionProvider")
    _gpus(monkeypatch)

    assert _check(monkeypatch)["status"] == "pass"


def test_readiness_passes_when_the_cpu_is_chosen(monkeypatch):
    _providers(monkeypatch, "CUDAExecutionProvider", "CPUExecutionProvider")
    _gpus(monkeypatch, "NVIDIA L4 (23034 MiB)")
    monkeypatch.setattr(settings, "compute_device", "cpu")

    check = _check(monkeypatch)

    assert check["status"] == "pass" and "COMPUTE_DEVICE=cpu" in check["detail"]


def test_status_names_hardware_and_packages_only(monkeypatch):
    _providers(monkeypatch, "AzureExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider")
    _gpus(monkeypatch, "NVIDIA L4 (23034 MiB)")
    _cuda_whisper(monkeypatch)
    compute_device.note("reranker", "cuda")

    report = compute_device.status()

    assert report["planned"] == "cuda" and report["reranker"] == "cuda" and report["embedding"] is None
    assert report["onnx_providers"] == ["CUDAExecutionProvider", "CPUExecutionProvider"]
    assert report["gpus"] == ["NVIDIA L4 (23034 MiB)"]


def test_hardware_profile_recommends_cuda_for_nvidia_and_cpu_when_forced(monkeypatch):
    monkeypatch.setattr(compute_device, "gpu_devices", lambda: [{
        "name": "NVIDIA RTX 4090",
        "vendor": "nvidia",
        "backend": "cuda",
        "vram_total_mb": 24576,
        "vram_free_mb": 23000,
        "unified_memory": False,
        "driver_version": "560.35",
        "compute_capability": "8.9",
    }])
    monkeypatch.setattr(compute_device, "_memory_info_mb", lambda: (65536, 48000))
    monkeypatch.setattr(compute_device, "_disk_info_mb", lambda: (500000, 200000))
    monkeypatch.setattr(compute_device, "_cpu_info", lambda: ("AMD Ryzen 9", 16))

    prof = compute_device.hardware_profile()
    assert prof["recommended_llama_backend"] == "cuda"
    assert prof["vram_total_mb"] == 24576
    assert "NVIDIA RTX 4090" in prof["summary"]
    assert "24 GB VRAM" in prof["summary"]

    monkeypatch.setattr(settings, "compute_device", "cpu")
    assert compute_device.hardware_profile()["recommended_llama_backend"] == "cpu"

