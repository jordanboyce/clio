"""Local LLM management endpoints (managed llama.cpp runtime & GGUF downloads)."""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel

from api.deps import require_admin
from services.llamacpp_service import llamacpp_manager

logger = logging.getLogger(__name__)

router = APIRouter()


class RuntimeInstallRequest(BaseModel):
    force: bool = False


class DownloadModelRequest(BaseModel):
    catalog_id: Optional[str] = None
    quant: Optional[str] = None
    repo_id: Optional[str] = None
    filename: Optional[str] = None


class UseLocalModelRequest(BaseModel):
    model_id: str
    ctx_size: Optional[int] = None
    gpu_layers: Optional[int] = None


@router.get(
    "/api/local-models/status",
    summary="Hardware profile, llama.cpp runtime status, downloads, and hardware-matched catalog",
    tags=["local-models"],
)
def local_models_status():
    return llamacpp_manager.full_status()


@router.post(
    "/api/local-models/runtime/install",
    summary="Download and install the official llama.cpp runtime for this hardware",
    tags=["local-models"],
)
def install_llamacpp_runtime(req: RuntimeInstallRequest = RuntimeInstallRequest()):
    require_admin("install the local llama.cpp runtime")
    try:
        return llamacpp_manager.install_runtime(force=req.force)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error(f"llama.cpp runtime install error: {e}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.get(
    "/api/local-models/runtime/progress",
    summary="Current llama.cpp runtime installation progress",
    tags=["local-models"],
)
def llamacpp_runtime_progress():
    return llamacpp_manager.runtime_status()


@router.post(
    "/api/local-models/download",
    summary="Download a hardware-matched catalog model or Hugging Face GGUF file",
    tags=["local-models"],
)
def start_model_download(req: DownloadModelRequest):
    require_admin("download local models")
    try:
        return llamacpp_manager.start_download(
            catalog_id=req.catalog_id,
            quant=req.quant,
            repo_id=req.repo_id,
            filename=req.filename,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error(f"Model download error: {e}")
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e))


@router.post(
    "/api/local-models/download/{download_id}/pause",
    summary="Pause an active GGUF download",
    tags=["local-models"],
)
def pause_model_download(download_id: str):
    require_admin("manage local model downloads")
    try:
        return llamacpp_manager.pause_download(download_id)
    except KeyError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.post(
    "/api/local-models/download/{download_id}/resume",
    summary="Resume a paused or failed GGUF download",
    tags=["local-models"],
)
def resume_model_download(download_id: str):
    require_admin("manage local model downloads")
    try:
        return llamacpp_manager.resume_download(download_id)
    except KeyError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.delete(
    "/api/local-models/download/{download_id}",
    summary="Cancel a GGUF download and delete its partial file",
    tags=["local-models"],
)
def cancel_model_download(download_id: str):
    require_admin("manage local model downloads")
    try:
        llamacpp_manager.cancel_download(download_id)
        return {"cancelled": True, "id": download_id}
    except KeyError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.post(
    "/api/local-models/use",
    summary="Start managed llama-server with a downloaded GGUF model",
    tags=["local-models"],
)
def use_local_model(req: UseLocalModelRequest):
    require_admin("start a local model server")
    try:
        return llamacpp_manager.start_server(
            model_id=req.model_id,
            ctx_size=req.ctx_size,
            gpu_layers=req.gpu_layers,
            persist_active=True,
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except (ValueError, RuntimeError) as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.post(
    "/api/local-models/stop",
    summary="Stop the managed llama-server and free GPU/RAM memory",
    tags=["local-models"],
)
def stop_local_model():
    require_admin("stop the local model server")
    llamacpp_manager.stop_server()
    return llamacpp_manager.runtime_status()


@router.delete(
    "/api/local-models/models/{model_id:path}",
    summary="Delete a downloaded GGUF model from disk",
    tags=["local-models"],
)
def delete_local_model(model_id: str):
    require_admin("delete local models")
    try:
        llamacpp_manager.delete_model(model_id)
        return {"deleted": True, "id": model_id}
    except FileNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.get(
    "/api/local-models/search",
    summary="Search Hugging Face for GGUF models",
    tags=["local-models"],
)
def search_hf_gguf(q: str = Query(..., min_length=1, max_length=120)):
    try:
        return {"results": llamacpp_manager.search_huggingface(q)}
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Hugging Face search failed: {e}")


@router.get(
    "/api/local-models/hf-files",
    summary="List GGUF files in a Hugging Face repo with hardware-fit ratings",
    tags=["local-models"],
)
def list_hf_repo_files(repo_id: str = Query(..., min_length=3, max_length=220)):
    try:
        return {"repo_id": repo_id, "files": llamacpp_manager.list_repo_gguf_files(repo_id)}
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Could not read {repo_id}: {e}")
