"""Tasks and skills: what a collection is for, kept with its material.

A task is a unit of work the collection's documents support — a craft
procedure, an outage evolution, a licensing deliverable — and cites the
documents that govern it. A skill is a capability those tasks draw on, citing
the documents that teach or define it. Both live in the collection's own
metadata.db (services/metadata_store.py), so a backup, a bundle and a copy
carry them with the rest of the collection, and the bundle sweep leaves
behind any row whose cited documents are not coming along.

Reading follows collection access; creating and changing is the owner's, the
same authority as the coverage questions and static answers this sits beside.
"""

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from middleware.user_context import get_current_user_id
from api.deps import get_indexer, require_collection_access
from services import audit

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_TASKS = 500
MAX_SKILLS = 200


def _store(collection_id: str):
    try:
        indexer = get_indexer(collection_id)  # read access check
    except ValueError as e:
        # Unknown or invisible: 404, so collection ids cannot be probed.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    store = indexer.vector_store.metadata_store
    if store is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                             detail="This collection's metadata is not open")
    return store


class DocumentCitation(BaseModel):
    """A document a task or skill is governed or taught by."""
    document_id: str = Field(..., min_length=1, max_length=64)


class SkillRequest(BaseModel):
    """A field left out is left alone on update; on create it is empty."""
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    description: Optional[str] = Field(None, max_length=2000)
    documents: Optional[List[DocumentCitation]] = Field(None, max_length=50)


class TaskRequest(BaseModel):
    """A field left out is left alone on update; on create it is empty."""
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    description: Optional[str] = Field(None, max_length=2000)
    documents: Optional[List[DocumentCitation]] = Field(None, max_length=50)
    skills: Optional[List[int]] = Field(None, max_length=50)


def _validated_documents(store, body) -> List[Dict[str, str]]:
    """Citations the collection actually holds, snapshotted like a coverage
    question's, so the row stays readable after its document is deleted."""
    out: List[Dict[str, str]] = []
    for citation in body.documents or []:
        info = store.get_document_info(citation.document_id)
        if not info:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Document '{citation.document_id}' is not in this collection",
            )
        out.append({"document_id": citation.document_id, "filename": info.get("filename") or ""})
    return out


def _validated_skills(store, ids: List[int]) -> List[int]:
    kept = sorted({int(i) for i in ids})
    for skill_id in kept:
        if store.get_skill(skill_id) is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Skill {skill_id} is not in this collection",
            )
    return kept


# ── Skills ──────────────────────────────────────────────────────────────

@router.get(
    "/api/collections/{collection_id}/skills",
    summary="The skills this collection's material teaches",
    tags=["collections"],
)
def list_skills(collection_id: str, user_id: str = Depends(get_current_user_id)):
    return _store(collection_id).list_skills()


@router.post(
    "/api/collections/{collection_id}/skills",
    summary="Add a skill with the documents that teach it",
    tags=["collections"],
    status_code=status.HTTP_201_CREATED,
)
def create_skill(collection_id: str, body: SkillRequest,
                user_id: str = Depends(get_current_user_id)):
    require_collection_access(collection_id, user_id, owner=True)
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="A skill needs a name")
    store = _store(collection_id)
    documents = _validated_documents(store, body)
    if len(store.list_skills()) >= MAX_SKILLS:
        raise HTTPException(status_code=400, detail="This collection already holds too many skills")
    skill_id = store.add_skill(name, (body.description or "").strip(),
                               documents, created_by=user_id)
    audit.record("skill.create", actor=user_id, collection_id=collection_id,
                 target=str(skill_id), detail={"documents": len(documents)})
    return store.get_skill(skill_id)


@router.put(
    "/api/collections/{collection_id}/skills/{skill_id}",
    summary="Change a skill",
    tags=["collections"],
)
def update_skill(collection_id: str, skill_id: int, body: SkillRequest,
                 user_id: str = Depends(get_current_user_id)):
    require_collection_access(collection_id, user_id, owner=True)
    store = _store(collection_id)
    if store.get_skill(skill_id) is None:
        raise HTTPException(status_code=404, detail="No such skill")
    name = body.name.strip() if body.name is not None else None
    if name == "":
        raise HTTPException(status_code=400, detail="A skill needs a name")
    documents = _validated_documents(store, body) if body.documents is not None else None
    if not store.update_skill(skill_id, name, body.description, documents):
        raise HTTPException(status_code=404, detail="No such skill")
    audit.record("skill.update", actor=user_id, collection_id=collection_id, target=str(skill_id))
    return store.get_skill(skill_id)


@router.delete(
    "/api/collections/{collection_id}/skills/{skill_id}",
    summary="Remove a skill (tasks keep running without it)",
    tags=["collections"],
)
def delete_skill(collection_id: str, skill_id: int,
                 user_id: str = Depends(get_current_user_id)):
    require_collection_access(collection_id, user_id, owner=True)
    if not _store(collection_id).delete_skill(skill_id):
        raise HTTPException(status_code=404, detail="No such skill")
    audit.record("skill.delete", actor=user_id, collection_id=collection_id, target=str(skill_id))
    return {"deleted": skill_id}


# ── Tasks ────────────────────────────────────────────────────────────────

@router.get(
    "/api/collections/{collection_id}/tasks",
    summary="The tasks this collection's material supports",
    tags=["collections"],
)
def list_tasks(collection_id: str, user_id: str = Depends(get_current_user_id)) -> Dict[str, Any]:
    store = _store(collection_id)
    skills = {s["id"]: s["name"] for s in store.list_skills()}
    tasks = []
    for task in store.list_tasks():
        task = {**task, "skills": [{"id": i, "name": skills.get(i)}
                                   for i in task.pop("skill_ids", [])]}
        tasks.append(task)
    return {"tasks": tasks, "skills": store.list_skills()}


@router.post(
    "/api/collections/{collection_id}/tasks",
    summary="Add a task with the documents that govern it",
    tags=["collections"],
    status_code=status.HTTP_201_CREATED,
)
def create_task(collection_id: str, body: TaskRequest,
                user_id: str = Depends(get_current_user_id)):
    require_collection_access(collection_id, user_id, owner=True)
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="A task needs a name")
    store = _store(collection_id)
    documents = _validated_documents(store, body)
    skills = _validated_skills(store, body.skills or [])
    if len(store.list_tasks()) >= MAX_TASKS:
        raise HTTPException(status_code=400, detail="This collection already holds too many tasks")
    task_id = store.add_task(name, (body.description or "").strip(),
                             documents, skills, created_by=user_id)
    audit.record("task.create", actor=user_id, collection_id=collection_id,
                 target=str(task_id), detail={"documents": len(documents), "skills": len(skills)})
    return {"id": task_id}


@router.put(
    "/api/collections/{collection_id}/tasks/{task_id}",
    summary="Change a task",
    tags=["collections"],
)
def update_task(collection_id: str, task_id: int, body: TaskRequest,
                user_id: str = Depends(get_current_user_id)):
    require_collection_access(collection_id, user_id, owner=True)
    store = _store(collection_id)
    if not any(t["id"] == task_id for t in store.list_tasks()):
        raise HTTPException(status_code=404, detail="No such task")
    name = body.name.strip() if body.name is not None else None
    if name == "":
        raise HTTPException(status_code=400, detail="A task needs a name")
    documents = _validated_documents(store, body) if body.documents is not None else None
    skills = _validated_skills(store, body.skills) if body.skills is not None else None
    if not store.update_task(task_id, name, body.description, documents, skills):
        raise HTTPException(status_code=404, detail="No such task")
    audit.record("task.update", actor=user_id, collection_id=collection_id, target=str(task_id))
    return {"id": task_id}


@router.delete(
    "/api/collections/{collection_id}/tasks/{task_id}",
    summary="Remove a task",
    tags=["collections"],
)
def delete_task(collection_id: str, task_id: int,
                user_id: str = Depends(get_current_user_id)):
    require_collection_access(collection_id, user_id, owner=True)
    if not _store(collection_id).delete_task(task_id):
        raise HTTPException(status_code=404, detail="No such task")
    audit.record("task.delete", actor=user_id, collection_id=collection_id, target=str(task_id))
    return {"deleted": task_id}
