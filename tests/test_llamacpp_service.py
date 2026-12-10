"""Tests for managed llama.cpp local models, hardware model fitting, and provider integration."""

from __future__ import annotations

import tarfile
import zipfile
from io import BytesIO
from pathlib import Path

import pytest

from config import settings
from services import ai_service, data_controls, llamacpp_service
from services.llamacpp_service import (
    LLAMACPP_CATALOG,
    LlamaCppManager,
    evaluate_model_fit,
    pick_best_quant,
)


def _hw(vram_gb=0, ram_gb=16, backend="cpu", unified=False, cores=8):
    gpus = []
    if vram_gb > 0:
        gpus.append({
            "name": "Apple M3 Max (Metal)" if unified else f"Test GPU ({vram_gb}GB)",
            "vendor": "apple" if unified else "nvidia",
            "backend": backend,
            "vram_total_mb": int(vram_gb * 1024),
            "vram_free_mb": int(vram_gb * 1024),
            "unified_memory": unified,
        })
    return {
        "os": "darwin" if unified else "linux",
        "arch": "arm64" if unified else "x86_64",
        "cpu_cores": cores,
        "ram_total_mb": int(ram_gb * 1024),
        "ram_available_mb": int(ram_gb * 1024 * 0.8),
        "disk_free_mb": 200 * 1024,
        "gpus": gpus,
        "vram_total_mb": int(vram_gb * 1024),
        "vram_free_mb": int(vram_gb * 1024),
        "unified_memory": unified,
        "recommended_llama_backend": backend,
        "summary": "test-hw",
    }


def test_evaluate_model_fit_rates_gpu_hybrid_and_too_large():
    hw_8gb = _hw(vram_gb=8, ram_gb=16, backend="cuda")
    small = evaluate_model_fit(size_gb=2.5, params_b=4.0, hardware=hw_8gb)
    medium = evaluate_model_fit(size_gb=9.0, params_b=14.8, hardware=hw_8gb)
    huge = evaluate_model_fit(size_gb=42.5, params_b=70.6, hardware=hw_8gb)

    assert small["fit"] == "gpu"
    assert small["recommended_gpu_layers"] == 999
    assert small["estimated_tps"] and small["estimated_tps"] > 20

    assert medium["fit"] == "hybrid"
    assert medium["recommended_gpu_layers"] > 0

    assert huge["fit"] == "too_large"
    assert huge["estimated_tps"] is None


def test_evaluate_model_fit_apple_unified_memory():
    hw_mac = _hw(vram_gb=48, ram_gb=64, backend="metal", unified=True)
    fit = evaluate_model_fit(size_gb=19.8, params_b=32.8, default_context=32768, max_context=65536, hardware=hw_mac)

    assert fit["fit"] == "gpu"
    assert fit["fit_label"] == "Fits in unified memory"
    assert fit["recommended_ctx"] >= 32768
    assert fit["recommended_gpu_layers"] == 999


def test_evaluate_model_fit_cpu_only_machine():
    hw_cpu = _hw(vram_gb=0, ram_gb=16, backend="cpu", cores=8)
    small = evaluate_model_fit(size_gb=2.5, params_b=4.0, hardware=hw_cpu)
    huge = evaluate_model_fit(size_gb=19.8, params_b=32.8, hardware=hw_cpu)

    assert small["fit"] == "hybrid"
    assert small["fit_label"] == "Runs on CPU + RAM"
    assert small["recommended_gpu_layers"] == 0
    assert huge["fit"] == "too_large"


def test_pick_best_quant_prefers_higher_quality_when_vram_allows():
    qwen8b = next(c for c in LLAMACPP_CATALOG if c["id"] == "qwen3-8b")

    q_big, fit_big = pick_best_quant(qwen8b, _hw(vram_gb=24, ram_gb=64, backend="cuda"))
    assert q_big["quant"] == "Q8_0"
    assert fit_big["fit"] == "gpu"

    q_small, fit_small = pick_best_quant(qwen8b, _hw(vram_gb=8, ram_gb=16, backend="cuda"))
    assert q_small["quant"] == "Q4_K_M"
    assert fit_small["fit"] == "gpu"


def test_catalog_for_hardware_marks_recommendation_and_sorts_best_first(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    mgr = LlamaCppManager()

    # 24 GB VRAM + 64 GB RAM: 70B fits as hybrid; best GPU model is recommended first.
    rows_big = mgr.catalog_for_hardware(_hw(vram_gb=24, ram_gb=64, backend="cuda"))
    assert rows_big[0]["recommended_for_hardware"] is True
    assert rows_big[0]["fit"] == "gpu"
    assert rows_big[-1]["fit"] == "hybrid"

    # 8 GB VRAM + 16 GB RAM: 70B is too_large and sorted to the end.
    rows_mid = mgr.catalog_for_hardware(_hw(vram_gb=8, ram_gb=16, backend="cuda"))
    assert rows_mid[0]["recommended_for_hardware"] is True
    assert rows_mid[0]["fit"] == "gpu"
    assert rows_mid[-1]["fit"] == "too_large"


def test_select_release_asset_matches_platform_and_backend():
    assets = [
        {"name": "llama-b5000-bin-ubuntu-x64.tar.gz", "browser_download_url": "https://example/cpu.tar.gz"},
        {"name": "llama-b5000-bin-ubuntu-vulkan-x64.tar.gz", "browser_download_url": "https://example/vulkan.tar.gz"},
        {"name": "llama-b5000-bin-ubuntu-cuda-x64.tar.gz", "browser_download_url": "https://example/cuda.tar.gz"},
        {"name": "llama-b5000-bin-macos-arm64.tar.gz", "browser_download_url": "https://example/mac.tar.gz"},
        {"name": "llama-b5000-bin-win-cuda-cu12.4-x64.zip", "browser_download_url": "https://example/wincuda.zip"},
        {"name": "llama-b5000-bin-win-cpu-x64.zip", "browser_download_url": "https://example/wincpu.zip"},
    ]

    assert "cuda" in LlamaCppManager.select_release_asset(assets, "linux", "x86_64", "cuda")["name"]
    assert "vulkan" in LlamaCppManager.select_release_asset(assets, "linux", "x86_64", "vulkan")["name"]
    assert LlamaCppManager.select_release_asset(assets, "linux", "x86_64", "cpu")["name"].endswith("ubuntu-x64.tar.gz")
    assert "macos-arm64" in LlamaCppManager.select_release_asset(assets, "darwin", "arm64", "metal")["name"]
    assert "win-cuda" in LlamaCppManager.select_release_asset(assets, "windows", "x86_64", "cuda")["name"]
    assert "win-cpu" in LlamaCppManager.select_release_asset(assets, "windows", "x86_64", "cpu")["name"]


def test_safe_extract_rejects_path_traversal(tmp_path):
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../escape.txt", "boom")
    with pytest.raises(ValueError, match="unsafe archive member"):
        LlamaCppManager._safe_extract(evil_zip, tmp_path / "out")

    evil_tar = tmp_path / "evil.tar.gz"
    with tarfile.open(evil_tar, "w:gz") as tf:
        info = tarfile.TarInfo(name="../escape.txt")
        data = b"boom"
        info.size = len(data)
        tf.addfile(info, BytesIO(data))
    with pytest.raises(ValueError, match="unsafe archive member"):
        LlamaCppManager._safe_extract(evil_tar, tmp_path / "out2")


def test_offline_mode_blocks_downloads_but_allows_llamacpp_provider(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "offline_mode", True)

    mgr = LlamaCppManager()
    with pytest.raises(ValueError, match="offline mode"):
        mgr.install_runtime()
    with pytest.raises(ValueError, match="offline mode"):
        mgr.start_download(catalog_id="qwen3-4b")
    with pytest.raises(ValueError, match="offline mode"):
        mgr.search_huggingface("qwen")

    # Local provider creation is allowed in offline mode and stays internal!
    provider = ai_service.create_provider("llamacpp")
    assert isinstance(provider, ai_service.LlamaCppProvider)
    assert provider.external is False
    assert data_controls.model_is_external("llamacpp") is False


def test_discovers_manually_placed_gguf_files(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    gguf_dir = tmp_path / "models" / "gguf"
    gguf_dir.mkdir(parents=True)
    fake_model = gguf_dir / "Qwen3-4B-Q4_K_M.gguf"
    fake_model.write_bytes(b"GGUF" + b"\x00" * 1024)

    mgr = LlamaCppManager()
    found = mgr.list_downloaded_models(_hw(vram_gb=8, ram_gb=16, backend="cuda"))

    assert len(found) == 1
    assert found[0]["filename"] == "Qwen3-4B-Q4_K_M.gguf"
    assert found[0]["quant"] == "Q4_K_M"
    assert found[0]["params_b"] == 4.0
    assert found[0]["fit"] == "gpu"
