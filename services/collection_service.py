"""Collection service for managing document collections.

Each collection has:
- Its own directory for documents
- Its own FAISS index
- Its own settings (chunk size, overlap, etc.)
- An owner (user_id) for multi-user isolation
"""

import logging
import shutil
import time
from pathlib import Path
from typing import Optional, Dict, Any, List, Tuple

from services import authored_text
from services.app_database import app_db
from config import settings

logger = logging.getLogger(__name__)


def checked_collection_settings(*, name=None, description=None, color=None,
                                chunk_size=None, chunk_overlap=None) -> Dict[str, int]:
    """Refuse values a collection cannot be opened with. Returns the chunk sizes as whole numbers.

    The global CHUNK_SIZE and CHUNK_OVERLAP were range-checked; a collection's
    own were stored as they came. An overlap larger than the chunk size, a
    size of 0 or the word "big" was accepted with 201, and the collection
    could then not be opened at all: every route answered 404 or 500. Both
    sizes are checked together, so pass the one already in force with the one
    being changed. Raises ValueError, one sentence for each problem.
    """
    from config import setting_problems

    problems = []
    for label, value, longest in (("name", name, None), ("description", description, None), ("color", color, 32)):
        if value is None:
            continue
        if not isinstance(value, str):
            problems.append(f"{label} must be text.")
        elif longest and len(value) > longest:
            problems.append(f"{label} must be at most {longest} characters.")
    sizes = {}
    for label, value in (("chunk_size", chunk_size), ("chunk_overlap", chunk_overlap)):
        if value is None:
            continue
        try:
            if isinstance(value, bool) or float(value) != int(float(value)):
                raise ValueError
            sizes[label] = int(float(value))
        except (TypeError, ValueError):
            problems.append(f"{label} must be a whole number (it is {value!r}).")
    if not problems:
        problems = setting_problems(sizes, env_names=False)
    if problems:
        raise ValueError(" ".join(problems))
    return sizes


# The folder of a deleted collection whose files were in use when it was deleted.
_DELETED_PREFIX = ".deleted-"


class CollectionService:
    """Manages document collections and their associated data."""

    def __init__(self, base_dir: Path = None):
        self.base_dir = base_dir or Path(settings.data_dir) / "collections"
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._ensure_collection_dirs("default")

    def _get_collection_dir(self, collection_id: str) -> Path:
        return self.base_dir / collection_id

    def _get_documents_dir(self, collection_id: str) -> Path:
        return self._get_collection_dir(collection_id) / "documents"

    def _get_indexes_dir(self, collection_id: str) -> Path:
        return self._get_collection_dir(collection_id) / "indexes"

    def _ensure_collection_dirs(self, collection_id: str):
        self._get_documents_dir(collection_id).mkdir(parents=True, exist_ok=True)
        self._get_indexes_dir(collection_id).mkdir(parents=True, exist_ok=True)

    def create_collection(
        self,
        name: str,
        description: str = "",
        color: str = "#3b82f6",
        chunk_size: int = 500,
        chunk_overlap: int = 50,
        embedding_model: str = None,
        owner_id: str = "default",
    ) -> Dict[str, Any]:
        """Create a new collection.

        Args:
            name: Collection name
            description: Collection description
            color: Hex color for UI
            chunk_size: Chunk size for text splitting
            chunk_overlap: Overlap between chunks
            embedding_model: Embedding model to use
            owner_id: User who owns this collection

        Returns:
            Collection details
        """
        sizes = checked_collection_settings(name=name, description=description, color=color,
                                            chunk_size=chunk_size, chunk_overlap=chunk_overlap)
        collection_id = app_db.create_collection(
            name=name,
            description=description,
            color=color,
            chunk_size=sizes["chunk_size"],
            chunk_overlap=sizes["chunk_overlap"],
            embedding_model=embedding_model,
            owner_id=owner_id,
            mcp_display_name=None,
            mcp_display_description=None,
        )
        self._ensure_collection_dirs(collection_id)
        logger.info(f"Created collection '{name}' with ID {collection_id} owner={owner_id}")
        return app_db.get_collection(collection_id)

    @staticmethod
    def _decode_guide_flag(collection: Dict[str, Any]) -> Dict[str, Any]:
        """Turn the stored scan verdict into the flag that applies to the guide.

        A guide saved before scanning existed has no verdict (NULL), so it is
        scanned here: old text is not a blind spot. ``guide_flag`` is a dict
        (``level``, ``categories``, ``reason``) or None.
        """
        stored = collection.get("guide_flag")
        collection["guide_flag"] = authored_text.effective_flag(
            collection.get("guide"), authored_text.load_flag(stored), scanned=stored is not None,
        )
        return collection

    def get_collection(self, collection_id: str) -> Optional[Dict[str, Any]]:
        row = app_db.get_collection(collection_id)
        return self._decode_guide_flag(row) if row else None

    def source_file_paths(self, collection_id: str) -> List[Path]:
        """Every source file behind a collection, as paths on disk.

        Uploaded and agent-written sources live in the collection's documents
        directory; local references live wherever they were indexed from. Same
        two cases reindex_service walks, resolved here because cloning needs
        the file list and not the index.

        A held source is not in the list: it answers 404 to a reader, and a
        clone of the collection must not hand them its file, indexed fresh
        and clear in a copy of their own (the export leaves it out the same
        way).
        """
        from services import governance
        from services.indexer_manager import indexer_manager

        documents_dir = indexer_manager.get_documents_path(collection_id)
        paths: List[Path] = []
        seen: set = set()
        indexer = indexer_manager.get_indexer(collection_id)
        for doc in indexer.vector_store.metadata_store.list_documents():
            if governance.is_hidden(doc):
                continue
            source_path = doc.get("source_path")
            if (doc.get("source_type") or "upload") == "local_reference" and source_path:
                path = Path(source_path)
            else:
                from services.governance import document_file
                path = document_file(documents_dir, doc)
            key = str(path)
            if key in seen or not path.is_file():
                continue
            seen.add(key)
            paths.append(path)
        return paths

    def clone_collection(
        self,
        source_id: str,
        owner_id: str,
        name: Optional[str] = None,
        embedding_model: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Copy a collection's sources into a new collection owned by ``owner_id``.

        A clone is how someone works with a published collection on their own
        terms: they get their own copy, with the build settings inherited, and
        can reindex or rechunk it without touching the original. The copy is
        never published — releasing it is the new owner's decision.

        ``embedding_model`` builds the copy with another local model instead of
        the source's: the safe way to move a collection to a new model, since
        the copy is embedded from its source files and the original is never
        searched with a model that did not write its vectors.

        Returns the new collection with a ``job_id`` for the indexing job.
        Raises StorageLimitExceeded if the sources do not fit the caller's cap,
        and ValueError if the source has nothing to copy.
        """
        from services import storage_quota
        from services.upload_service import upload_service

        source = app_db.get_collection(source_id)
        if not source:
            raise ValueError(f"Collection '{source_id}' not found")

        if embedding_model is not None and (not isinstance(embedding_model, str) or not embedding_model.strip()):
            raise ValueError("embedding_model must be a model name")

        paths = self.source_file_paths(source_id)
        if not paths:
            raise ValueError("This collection has no sources to copy.")

        clone = self.create_collection(
            name=name or f"Copy of {source.get('name') or source_id}",
            description=source.get("description") or "",
            color=source.get("color") or "#3b82f6",
            chunk_size=source.get("chunk_size") or 500,
            chunk_overlap=source.get("chunk_overlap") or 50,
            embedding_model=(embedding_model.strip() if embedding_model else source.get("embedding_model")),
            owner_id=owner_id,
        )

        # The bulk job reserves per file, which would leave a half-copied
        # collection behind when the cap bites mid-run. Check the whole
        # transfer up front so an oversized clone is refused before any
        # bytes move, and drop the empty collection if it is.
        total = sum(p.stat().st_size for p in paths)
        try:
            storage_quota.check(clone["id"], total)
        except Exception:
            self.delete_collection(clone["id"])
            raise

        # The guide is part of how the collection answers, so it travels with
        # the copy; the governance label does too, because a clone holds the
        # same material as its source.
        # The classification is set before anything is indexed, so a copy of
        # local-only material is never embedded by an outside service.
        if source.get("guide") or source.get("sensitivity") or source.get("classification"):
            self.update_collection(
                collection_id=clone["id"],
                guide=source.get("guide"),
                sensitivity=source.get("sensitivity"),
                classification=source.get("classification") or None,
            )

        # What was decided about each source travels too: its marking, its
        # sensitivity label, its public address, what kind of source it is,
        # and the coverage questions about them. The decisions ride the one
        # indexing job that builds the copy (`source_decisions`), applied in
        # its per-file finalize as each source lands, so nothing is applied
        # after the job says it is done. A local-only marking is guarded for
        # the length of the job by the marker data_controls holds a
        # re-indexing collection with - the rows that carry the marking are
        # not all there yet - and cleared as they land; a source that never
        # lands keeps the copy closed, which is the safe side.
        # Failing to read what was decided fails the whole clone: a copy that
        # cannot know a source is marked local only must not be made.
        try:
            decisions, visible_ids = self._visible_sources(source_id)
        except Exception:
            self.delete_collection(clone["id"])
            raise
        self._clone_static_export_settings(source_id, clone["id"], visible_ids)
        self._clone_coverage_questions(source_id, clone["id"], visible_ids)
        self._clone_tasks_and_skills(source_id, clone["id"], visible_ids)
        if decisions:
            self._guard_clone_local_only(clone["id"], decisions)

        try:
            job_id = upload_service.start_local_index(
                file_paths=[str(p) for p in paths],
                collection_id=clone["id"],
                copy_to_library=True,
                uploaded_by=owner_id,
                source_decisions=decisions or None,
            )
        except Exception:
            # Without its job the copy holds nothing but its settings.
            self._clear_clone_marker(clone["id"])
            self.delete_collection(clone["id"])
            raise

        clone = app_db.get_collection(clone["id"])
        clone["job_id"] = job_id
        clone["cloned_from"] = source_id
        clone["permission"] = "owner"
        logger.info(
            f"Cloned collection {source_id} -> {clone['id']} "
            f"({len(paths)} sources, job {job_id}) owner={owner_id}"
        )
        return clone

    def _visible_sources(self, source_id: str) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
        """What each servable source of a collection carries with it, and
        which sources those are.

        A source's marking, sensitivity label, public address and what kind
        of source it is are decisions about the source, so they belong to
        its copy. A held source is not in the answer at all: it answers 404
        to a reader, and a clone must not hand them its file or what was
        derived from it. Nothing here is best effort - a collection whose
        decisions cannot be read is not one to copy.
        """
        from services import governance
        from services.indexer_manager import indexer_manager

        indexer = indexer_manager.get_indexer(source_id)
        store = indexer.vector_store.metadata_store if indexer else None
        if store is None:
            raise RuntimeError(f"Could not open the index of collection '{source_id}'")
        decisions: Dict[str, Dict[str, Any]] = {}
        visible_ids: List[str] = []
        for row in store.list_documents():
            if governance.is_hidden(row):
                continue
            visible_ids.append(row["document_id"])
            # list_documents does not read every column; the full row does.
            doc = store.get_document_info(row["document_id"]) or row
            keep = {field: doc.get(field) for field in
                    ("classification", "sensitivity", "public_url") if doc.get(field)}
            # 'upload' is what indexing writes anyway; every other kind is a
            # decision (a pasted note, a link) the copy must keep.
            if doc.get("source_type") not in (None, "", "upload"):
                keep["source_type"] = doc["source_type"]
                if doc.get("source_path"):
                    keep["source_path"] = doc["source_path"]
            if keep:
                decisions[row["document_id"]] = keep
        return decisions, visible_ids

    def _guard_clone_local_only(self, clone_id: str,
                                 decisions: Dict[str, Dict[str, Any]]) -> None:
        """Hold the copy closed to outside services until its marked sources land.

        The marker is the one data_controls holds a re-indexing collection
        with (``reindex-local-only``): the rows that carry the marking are
        not all there yet. It is cleared as the marked sources land
        (``apply_source_decision``); a source that never lands keeps the
        copy closed, which is the safe side.
        """
        from services import data_controls
        from services.reindex_service import REINDEX_LOCAL_ONLY

        if not any(data_controls.is_local_only(keep.get("classification"))
                   for keep in decisions.values()):
            return
        marker = self.get_indexes_path(clone_id) / REINDEX_LOCAL_ONLY
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("cloned from a collection with local-only sources\n",
                          encoding="utf-8")

    def _clear_clone_marker(self, clone_id: str) -> None:
        """Open a copy again (its job was refused, so nothing is being built)."""
        from services.reindex_service import REINDEX_LOCAL_ONLY

        (self.get_indexes_path(clone_id) / REINDEX_LOCAL_ONLY).unlink(missing_ok=True)

    def _clone_static_export_settings(self, source_id: str, clone_id: str,
                                      visible_ids: List[str]) -> None:
        """The addresses a static export links to, and the answers written to
        publish with it, are part of how the owner works with the collection:
        the copy keeps them, the answers waiting for approval there as an
        import's do.

        An answer is derived from the passages it cites, so one written from
        a source the clone leaves out (held, deleted) is not copied: it is
        not the reader's to get, exactly as in a bundle.
        """
        try:
            import sqlite3

            from services.static_export import address_settings, answers, disclosure, restore_address_settings

            restore_address_settings(clone_id, address_settings(source_id))
            carried_disclosure = disclosure.carried(source_id)
            if carried_disclosure:
                disclosure.restore(clone_id, carried_disclosure)
            carried = answers.carried(source_id)
            if not carried:
                return
            db = self.get_indexes_path(source_id) / "metadata.db"
            with sqlite3.connect(db) as conn:
                marks = ",".join("?" * len(visible_ids))
                rows = (conn.execute(f"SELECT chunk_id FROM chunks "
                                     f"WHERE document_id IN ({marks})", visible_ids)
                        if visible_ids else [])
                citable = {r[0] for r in rows}
            kept = [row for row in carried
                    if all(str(c) in citable for c in (row.get("citations") or []))]
            if kept:
                answers.restore(clone_id, kept)
        except Exception as e:  # noqa: BLE001 - never fail a clone for this
            logger.warning(f"Could not copy the static export settings to clone '{clone_id}': {e}")

    def _clone_coverage_questions(self, source_id: str, clone_id: str,
                                  visible_ids: List[str]) -> None:
        """The questions an owner wrote about the collection, with the sources
        that should answer them. The sources keep their ids in the copy (a
        document's id is the hash of its bytes), so the questions name them
        correctly - and a question about a source the clone leaves out goes
        with that source, as it does in a bundle."""
        try:
            from services.indexer_manager import indexer_manager
            from services.metadata_store import MetadataStore

            source_store = indexer_manager.get_indexer(source_id).vector_store.metadata_store
            questions = source_store.list_coverage_questions() if source_store else []
            present = set(visible_ids)
            kept = []
            for question in questions:
                expected = question.get("expected_documents")
                if not isinstance(expected, list):
                    continue  # unreadable, so nothing vouches for what it names
                if all((d or {}).get("document_id") in present for d in expected if isinstance(d, dict)):
                    kept.append(question)
            if not kept:
                return
            clone_store = MetadataStore(self.get_indexes_path(clone_id) / "metadata.db")
            for question in kept:
                clone_store.add_coverage_question(question["question"],
                                                  question.get("expected_documents") or [],
                                                  created_by=question.get("created_by"))
        except Exception as e:  # noqa: BLE001 - never fail a clone for this
            logger.warning(f"Could not copy the coverage questions to clone '{clone_id}': {e}")

    def _clone_tasks_and_skills(self, source_id: str, clone_id: str,
                                 visible_ids: List[str]) -> None:
        """What this collection is for comes with the copy: every task and
        skill whose cited documents are all visible, their skill links kept
        whole. A task whose governing document was held or deleted stays
        behind, exactly as in a bundle."""
        try:
            from services.indexer_manager import indexer_manager
            from services.metadata_store import MetadataStore

            source_store = indexer_manager.get_indexer(source_id).vector_store.metadata_store
            if source_store is None:
                return
            present = set(visible_ids)
            kept_skills = {s["id"]: s for s in source_store.list_skills()
                           if all(d.get("document_id") in present for d in s["documents"])}
            tasks = [t for t in source_store.list_tasks()
                     if all(d.get("document_id") in present for d in t["documents"])]
            if not kept_skills and not tasks:
                return
            clone_store = MetadataStore(self.get_indexes_path(clone_id) / "metadata.db")
            for skill in kept_skills.values():
                clone_store.add_skill(skill["name"], skill["description"],
                                      skill["documents"], created_by=skill.get("created_by"))
            remap: Dict[int, int] = {}
            for clone_skill in clone_store.list_skills():
                for old_id, skill in kept_skills.items():
                    if skill["name"] == clone_skill["name"] and old_id not in remap:
                        remap[old_id] = clone_skill["id"]
            for task in tasks:
                skills = [remap[i] for i in task["skill_ids"] if i in remap]
                clone_store.add_task(task["name"], task["description"], task["documents"],
                                     skills, created_by=task.get("created_by"))
        except Exception as e:  # noqa: BLE001 - never fail a clone for this
            logger.warning(f"Could not copy the tasks and skills to clone '{clone_id}': {e}")

    def get_all_collections(self, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Get all collections visible to a user.

        With private collections off: returns all (shared appliance).

        With private collections on, returns team collections (owner empty or
        "default"), the user's own, and collections shared with them. When
        user_id is omitted, the identity bound to the current request is used,
        so callers with no user in reach — chat's scope=all fan-out, the /mcp
        tools — are scoped automatically. Anonymous callers see team
        collections only.
        """
        return [self._decode_guide_flag(c) for c in self._visible_collections(user_id)]

    def _visible_collections(self, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        if not settings.private_collections:
            return app_db.get_all_collections()

        if user_id is None:
            from middleware.user_context import get_request_user
            user_id = get_request_user()

        from services.governance import is_restricted
        from services.sharing_service import team_permission

        visible: List[Dict[str, Any]] = []
        seen: set = set()
        restricted: set = set()
        # Someone else's unpublished collections: out of sight unless a
        # share or a group grant below brings one in.
        hidden: Dict[str, Dict[str, Any]] = {}
        for c in app_db.get_all_collections():
            owner = (c.get('owner_id') or '').strip()
            if owner in ('', settings.default_user_id):
                c['permission'] = team_permission(user_id)
                c['team'] = True
            elif user_id and owner == user_id:
                c['permission'] = 'owner'
            elif is_restricted(c):
                # Same rule as sharing_service.check_collection_access: a
                # restricted collection reaches nobody but its owner.
                restricted.add(c['id'])
                continue
            elif c.get('published'):
                # Reviewed and released: everyone may read it and reach it
                # over MCP, nobody but its owner may change how it is built.
                c['permission'] = 'read'
            else:
                hidden[c['id']] = c
                continue
            visible.append(c)
            seen.add(c['id'])

        if user_id:
            for c in app_db.get_shared_collections(user_id):
                if c['id'] in restricted:
                    continue
                if c['id'] not in seen:
                    c['permission'] = c.get('permission', 'read')
                    visible.append(c)
                    seen.add(c['id'])
                else:
                    # Already visible because it is published — but an explicit
                    # share may carry write, so take the stronger permission.
                    for existing in visible:
                        if existing['id'] == c['id'] and existing.get('permission') == 'read':
                            existing['permission'] = c.get('permission', 'read')
                            existing['shared'] = True
                            break

            # Collections shared with a group this person's sign-in lists.
            # Same rules as a share: never a restricted one, and where two
            # grants apply the wider one holds.
            from middleware.user_context import get_request_groups
            from services import groups as group_service

            for grant in group_service.grants_for(get_request_groups(user_id)):
                cid = grant.get('collection_id')
                permission = grant.get('permission') or 'read'
                if cid in restricted:
                    continue
                if cid in seen:
                    for existing in visible:
                        if existing['id'] != cid:
                            continue
                        if existing.get('permission') in ('read', 'readwrite') and not existing.get('team'):
                            existing['permission'] = group_service.stronger(existing['permission'], permission)
                            existing['shared'] = True
                            existing.setdefault('shared_with_group', grant.get('group_name'))
                        break
                elif cid in hidden:
                    c = hidden[cid]
                    c['permission'] = permission
                    c['shared'] = True
                    c['shared_with_group'] = grant.get('group_name')
                    visible.append(c)
                    seen.add(cid)

        return visible

    def update_collection(
        self,
        collection_id: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
        color: Optional[str] = None,
        chunk_size: Optional[int] = None,
        chunk_overlap: Optional[int] = None,
        embedding_model: Optional[str] = None,
        guide: Optional[str] = None,
        sensitivity: Optional[str] = None,
        published: Optional[bool] = None,
        classification: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        # Every route that writes a guide (the PUT endpoint, bundle import,
        # clone) lands here, so the scan lives here too: the verdict is stored
        # with the text and cannot be skipped by a new caller. '' means
        # "scanned, clean"; NULL would mean "never scanned".
        if chunk_size is not None or chunk_overlap is not None:
            # Checked against the one that is staying, not only on its own.
            current = app_db.get_collection(collection_id) or {}
            sizes = checked_collection_settings(
                chunk_size=chunk_size if chunk_size is not None else current.get("chunk_size"),
                chunk_overlap=chunk_overlap if chunk_overlap is not None else current.get("chunk_overlap"),
            )
            chunk_size = sizes.get("chunk_size") if chunk_size is not None else None
            chunk_overlap = sizes.get("chunk_overlap") if chunk_overlap is not None else None
        checked_collection_settings(name=name, description=description, color=color)
        guide_flag = None
        if guide is not None:
            guide_flag = authored_text.dump_flag(authored_text.scan(guide, f"guide of {collection_id}"))
        app_db.update_collection(
            collection_id=collection_id,
            name=name,
            description=description,
            color=color,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            embedding_model=embedding_model,
            guide=guide,
            guide_flag=guide_flag,
            sensitivity=sensitivity,
            published=published,
            classification=classification,
        )
        row = app_db.get_collection(collection_id)
        return self._decode_guide_flag(row) if row else None

    def delete_collection(self, collection_id: str) -> bool:
        if collection_id == "default":
            logger.warning("Cannot delete default collection")
            return False

        if not app_db.delete_collection(collection_id):
            return False

        # The static export's saved answers and addresses live in the app
        # database under this collection's id (services/static_export). Gone
        # with the collection, not keyed to an id nothing will ever use
        # again - and not left behind by an import that failed either, which
        # unwinds through here.
        self._clear_collection_config(collection_id)

        collection_dir = self._get_collection_dir(collection_id)
        if collection_dir.exists():
            try:
                shutil.rmtree(collection_dir)
                logger.info(f"Deleted collection directory: {collection_dir}")
            except Exception as e:  # noqa: BLE001 - a locked file on Windows, usually
                # The collection is gone from the list, so its files must not
                # stay where a new collection could find them, or stay for
                # good with nothing pointing at them. Set aside under a name
                # no collection has, and removed at the next start.
                aside = self.base_dir / f"{_DELETED_PREFIX}{collection_id}-{int(time.time())}"
                try:
                    collection_dir.rename(aside)
                    logger.warning(f"Could not delete {collection_dir} ({e}); it was set aside as "
                                   f"{aside.name} and is removed at the next start.")
                except OSError:
                    logger.error(f"Could not delete the files of collection '{collection_id}' ({e}). "
                                 f"They are still at {collection_dir}; remove that folder by hand.")

        return True

    @staticmethod
    def _clear_collection_config(collection_id: str) -> None:
        """Remove the app-database settings keyed to one collection's id.

        Everything a deleted collection leaves in the config table is keyed
        by its id: the static export's saved answers, addresses and change
        baseline, and the source-change feed's memory of it. Left behind,
        each is a row nothing will ever read again - and one that names a
        collection that no longer exists.
        """
        try:
            from services.source_changes import _key as source_changes_key
            from services.static_export import answers, disclosure
            from services.static_export.addresses import _ADDRESS_SETTINGS
            from services.static_export.changes import _MEMORY

            for key in (answers._SETTINGS.format(collection_id),
                        disclosure._SETTINGS.format(collection_id),
                        _ADDRESS_SETTINGS.format(collection_id),
                        _MEMORY.format(collection_id),
                        source_changes_key(collection_id)):
                app_db.delete_config(key)
        except Exception as e:  # noqa: BLE001 - never fail a deletion for this
            logger.warning(f"Could not clear the settings of collection '{collection_id}': {e}")

    def sweep_deleted(self) -> int:
        """Remove the folders of deleted collections that could not be removed at the time.

        Runs at start-up, beside the job recovery, so the work folder of a
        crashed export or import (data/tmp, services/collection_bundle) is
        swept here too.
        """
        removed = 0
        for folder in self.base_dir.glob(f"{_DELETED_PREFIX}*"):
            shutil.rmtree(folder, ignore_errors=True)
            removed += 0 if folder.exists() else 1
        try:
            from services.collection_bundle import sweep_work_dir

            sweep_work_dir()
        except Exception as e:  # noqa: BLE001 - never a reason not to start
            logger.warning(f"Could not sweep the bundle work folder: {e}")
        return removed

    def get_documents_path(self, collection_id: str) -> Path:
        self._ensure_collection_dirs(collection_id)
        return self._get_documents_dir(collection_id)

    def get_staging_path(self, collection_id: str) -> Path:
        """Where background uploads wait for their job. Created on first use."""
        return self._get_collection_dir(collection_id) / ".staged"

    def get_figures_path(self, collection_id: str) -> Path:
        """Where figures pulled out of documents are stored (services/figures.py)."""
        return self._get_collection_dir(collection_id) / "figures"

    def get_artifacts_path(self, collection_id: str) -> Path:
        """Where saved artifacts keep their files. Created on first use."""
        return self._get_collection_dir(collection_id) / "artifacts"

    def get_indexes_path(self, collection_id: str) -> Path:
        self._ensure_collection_dirs(collection_id)
        return self._get_indexes_dir(collection_id)

    def add_document(self, collection_id: str, document_id: str):
        app_db.add_document_to_collection(collection_id, document_id)

    def apply_source_decision(self, collection_id: str, indexer: Any,
                              document_id: str,
                              decisions: Optional[Dict[str, Dict[str, Any]]]) -> None:
        """Write what was decided about a source onto its copy's row, as it lands.

        The local-index job calls this from its per-file finalize, inside the
        one job that builds a copy of a collection: a source's own decisions
        - its marking, its sensitivity label, its public address, what kind
        of source it is - reach the copy's freshly written row before the
        job reports itself done. The decision is spent when it is applied,
        and once no local-only marking is left waiting to land, the marker
        that held the copy closed for the length of the job is cleared; a
        source that never lands keeps it closed, which is the safe side.
        """
        if not decisions:
            return
        keep = decisions.get(document_id)
        if not keep:
            return
        store = indexer.vector_store.metadata_store
        if not store.get_document_info(document_id):
            return
        governance_kwargs = {field: keep[field] for field in ("classification", "sensitivity")
                             if keep.get(field)}
        if governance_kwargs:
            store.set_document_governance(document_id, **governance_kwargs)
        if keep.get("public_url"):
            store.set_document_public_url(document_id, keep["public_url"])
        if keep.get("source_type"):
            # A pasted note has no path (stored as NULL, as at ingest); pyright
            # cannot see that the store takes None for a text source.
            store.update_document_source(document_id, keep.get("source_path"),  # type: ignore[arg-type]
                                         keep["source_type"])
        decisions.pop(document_id, None)
        from services import data_controls
        from services.reindex_service import REINDEX_LOCAL_ONLY

        if not any(data_controls.is_local_only(k.get("classification"))
                   for k in decisions.values()):
            (self.get_indexes_path(collection_id) / REINDEX_LOCAL_ONLY).unlink(missing_ok=True)

    def remove_document(self, collection_id: str, document_id: str):
        app_db.remove_document_from_collection(collection_id, document_id)

    def remove_documents(self, collection_id: str, document_ids: Optional[List[str]] = None):
        """Remove these documents, or with ``None`` all of them, in one transaction."""
        app_db.remove_documents_from_collection(collection_id, document_ids)

    def get_collection_document_ids(self, collection_id: str) -> List[str]:
        return app_db.get_collection_documents(collection_id)

# Global instance
collection_service = CollectionService()
