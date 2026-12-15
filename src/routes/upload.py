import logging
import os
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
)

from src.config import Config
from src.context_upload import process_file_and_store
from src.globals import agent_dao, auth_service, progress_dao, user_dao
from src.models.agent import Agent
from src.models.users.user import User
from src.rag_service.dao.factory import get_context_dao, get_document_dao
from src.services.reembed import reembed_agent
from src.utils.path_dependencies import get_auth, require_user_or_access_key
from src.utils.provider_keys import resolve_provider_keys


logger = logging.getLogger(__name__)

router = APIRouter()

config = Config()

TEMP_FILES_DIR = Path("temp_files")
STALE_TEMP_FILE_SECONDS = 3600
_COPY_CHUNK_BYTES = 1024 * 1024


def sweep_stale_temp_files(
    directory: Path | None = None, max_age_seconds: int = STALE_TEMP_FILE_SECONDS
) -> None:
    """Delete files in the upload temp directory older than ``max_age_seconds``."""
    directory = TEMP_FILES_DIR if directory is None else directory
    if not directory.is_dir():
        return
    cutoff = time.time() - max_age_seconds
    for path in directory.iterdir():
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
                logger.info(f"Removed stale temp file: {path}")
        except OSError as e:
            logger.warning(f"Could not remove stale temp file {path}: {e}")


class _UploadTooLargeError(Exception):
    pass


def _save_upload(source, destination: Path, max_bytes: int) -> int:
    """Stream ``source`` to ``destination``; raise _UploadTooLargeError past max_bytes."""
    written = 0
    with open(destination, "wb") as buffer:
        while chunk := source.read(_COPY_CHUNK_BYTES):
            written += len(chunk)
            if written > max_bytes:
                raise _UploadTooLargeError
            buffer.write(chunk)
    return written


def _process_document_background(
    file_location: Path,
    agent_id: str,
    embedding_model: str,
    embedding_api_key: str | None,
    file_size_bytes: int,
    filename: str,
    task_id: str,
    kind: str | None = None,
):
    """Background task to process and store document.

    This function runs in a background thread, allowing the upload endpoint
    to return immediately while processing continues. Progress is tracked
    in the durable upload_tasks collection.
    """

    def update_progress(progress_percent: int, message: str):
        """Callback to update upload task progress."""
        progress_dao.update_upload_task(
            task_id,
            {
                "progress_percent": progress_percent,
                "message": message,
                "status": "processing",
            },
        )

    try:
        # Update progress: started
        progress_dao.update_upload_task(
            task_id,
            {
                "status": "processing",
                "progress_percent": 10,
                "started_at": datetime.now(UTC),
                "message": f"Extracting text from {filename}...",
            },
        )

        success, document_id = process_file_and_store(
            str(file_location),
            agent_id,
            embedding_model,
            file_size_bytes=file_size_bytes,
            embedding_api_key=embedding_api_key,
            progress_callback=update_progress,
            document_name=filename,
            kind=kind,
        )

        # Update progress: completed
        if success:
            progress_dao.update_upload_task(
                task_id,
                {
                    "status": "complete",
                    "progress_percent": 100,
                    "completed_at": datetime.now(UTC),
                    "message": f"Successfully processed {filename}",
                    "document_id": document_id,
                },
            )
            logger.info(
                f"Background processing completed for '{filename}': "
                f"document_id={document_id}, agent_id={agent_id}"
            )
        else:
            progress_dao.update_upload_task(
                task_id,
                {
                    "status": "failed",
                    "progress_percent": 0,
                    "completed_at": datetime.now(UTC),
                    "message": f"Failed to process {filename}",
                },
            )
            logger.error(f"Background processing failed for '{filename}'")

    except Exception as e:
        logger.error(f"Error in background processing of '{filename}': {e}")
        # Update progress: error
        progress_dao.update_upload_task(
            task_id,
            {
                "status": "error",
                "progress_percent": 0,
                "completed_at": datetime.now(UTC),
                "message": f"Error processing {filename}: {e!s}",
            },
        )
    finally:
        # Clean up temp file
        if file_location.exists():
            try:
                file_location.unlink()
                logger.debug(f"Cleaned up temp file: {file_location}")
            except Exception as e:
                logger.error(f"Failed to delete temp file {file_location}: {e}")


@router.post("/upload/agent")
def upload_document_for_agent(
    agent_id: str,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),  # noqa: B008
    kind: Annotated[Literal["world_lore", "educational"] | None, Form()] = None,
    authorize: Annotated[str | None, Depends(get_auth)] = None,
):
    """Upload a document for a specific agent with role-based access control.

    This endpoint creates or updates a document within an agent's knowledge base.
    If a document with the same name already exists for this agent, it will be updated.
    Document filtering is controlled by agent roles' document_access lists.

    The document processing (chunking, embedding, storage) happens asynchronously
    in the background, so this endpoint returns immediately after uploading the file.

    Args:
        agent_id: Unique identifier of the agent
        background_tasks: FastAPI background tasks handler (injected)
        file: The uploaded document file (txt, md, pdf, docx, etc.)
        kind: Optional form field, "world_lore" (canon inside the fiction) or
            "educational" (real-world material). Omitted: a new document is
            educational and a re-upload keeps the document's current kind.
        authorize (Annotated[AuthJWT, Depends()]): Jwt token object

    Returns:
        dict: Success message indicating upload received and processing started

    Raises:
        HTTPException: If authentication fails, agent not found, or file upload fails
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="No file uploaded")

    # Verify agent exists and access key is valid
    if os.getenv("DISABLE_AUTH", "").lower() != "true" and authorize is not None:
        auth_service.auth(authorize, agent_id)
    agent = agent_dao.get_agent_by_id(agent_id)

    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    # Never use the client's filename on disk: same-name uploads would collide.
    original_name = Path(file.filename).name
    task_id = str(uuid.uuid4())
    TEMP_FILES_DIR.mkdir(parents=True, exist_ok=True)
    file_location = TEMP_FILES_DIR / f"{task_id}{Path(original_name).suffix}"

    try:
        file_size_bytes = _save_upload(
            file.file, file_location, config.MAX_UPLOAD_MB * 1024 * 1024
        )

        # Initialize progress entry
        progress_dao.create_upload_task(
            {
                "task_id": task_id,
                "task_name": f"upload_{file.filename}",
                "filename": file.filename,
                "agent_id": agent_id,
                "status": "queued",
                "progress_percent": 0,
                "started_at": None,
                "completed_at": None,
                "message": f"Queued for processing: {file.filename}",
                "document_id": None,
                "created_at": datetime.now(UTC),
            }
        )

        # Schedule background processing
        background_tasks.add_task(
            _process_document_background,
            file_location=file_location,
            agent_id=agent_id,
            embedding_model=agent.embedding_model,
            embedding_api_key=resolve_provider_keys(agent, user_dao).embedding_api_key,
            file_size_bytes=file_size_bytes,
            filename=original_name,
            task_id=task_id,
            kind=kind,
        )

        logger.info(
            f"File '{file.filename}' uploaded for agent '{agent_id}', "
            f"processing started in background (task_id: {task_id})"
        )

        return {
            "message": "Document uploaded successfully, processing in background",
            "filename": file.filename,
            "agent_id": agent_id,
            "task_id": task_id,
            "status": "queued",
            "size_bytes": file_size_bytes,
        }

    except _UploadTooLargeError:
        file_location.unlink(missing_ok=True)
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds the {config.MAX_UPLOAD_MB} MB upload limit",
        ) from None
    except Exception as e:
        logger.error(f"Error uploading document: {e}")
        # Clean up temp file if upload failed
        file_location.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=str(e)) from e


def _reembed_background(
    agent_id: str,
    embedding_model: str,
    embedding_api_key: str | None,
    task_id: str,
):
    """Background task: re-embed the agent's chunks, reporting to the upload task."""

    def update_progress(progress_percent: int, message: str):
        progress_dao.update_upload_task(
            task_id,
            {
                "status": "processing",
                "progress_percent": progress_percent,
                "message": message,
            },
        )

    progress_dao.update_upload_task(
        task_id, {"status": "processing", "started_at": datetime.now(UTC)}
    )
    try:
        count = reembed_agent(
            agent_id,
            embedding_model,
            embedding_api_key,
            get_context_dao().collection,
            progress=update_progress,
        )
        progress_dao.update_upload_task(
            task_id,
            {
                "status": "complete",
                "progress_percent": 100,
                "completed_at": datetime.now(UTC),
                "message": f"Updated the embeddings of {count} chunks "
                f"with {embedding_model}",
            },
        )
    except Exception as e:  # noqa: BLE001 - any failure must end up on the task
        logger.error(f"Re-embedding agent '{agent_id}' failed: {e}")
        progress_dao.update_upload_task(
            task_id,
            {
                "status": "error",
                "progress_percent": 0,
                "completed_at": datetime.now(UTC),
                "message": f"Updating the embeddings failed: {e!s}",
            },
        )


@router.post("/documents/reembed")
def reembed_documents_for_agent(
    agent_id: str,
    background_tasks: BackgroundTasks,
    authorize: Annotated[str | None, Depends(get_auth)] = None,
):
    """Recompute the embeddings of all the agent's documents with its current embedding model.

    Use it after changing an agent's embedding model: the stored embeddings were made with
    the old model, and retrieval fails (IndexDimensionMismatchError) until they are redone.
    Works from the stored chunk text, so no files are uploaded again. Runs in the background;
    follow it with GET /upload/status/{task_id}. If the provider fails, nothing is changed.

    Raises:
        HTTPException: 404 if the agent does not exist or has no documents.
    """
    if os.getenv("DISABLE_AUTH", "").lower() != "true" and authorize is not None:
        auth_service.auth(authorize, agent_id)
    agent = agent_dao.get_agent_by_id(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")
    chunks = get_context_dao().collection.count_documents({"agent_id": agent_id})
    if chunks == 0:
        raise HTTPException(
            status_code=404, detail=f"Agent '{agent_id}' has no documents to update"
        )

    task_id = str(uuid.uuid4())
    progress_dao.create_upload_task(
        {
            "task_id": task_id,
            "task_name": "reembed",
            "filename": None,
            "agent_id": agent_id,
            "status": "queued",
            "progress_percent": 0,
            "started_at": None,
            "completed_at": None,
            "message": f"Queued: update {chunks} chunks to {agent.embedding_model}",
            "document_id": None,
            "created_at": datetime.now(UTC),
        }
    )
    background_tasks.add_task(
        _reembed_background,
        agent_id=agent_id,
        embedding_model=agent.embedding_model,
        embedding_api_key=resolve_provider_keys(agent, user_dao).embedding_api_key,
        task_id=task_id,
    )
    return {
        "task_id": task_id,
        "agent_id": agent_id,
        "status": "queued",
        "chunks": chunks,
        "embedding_model": agent.embedding_model,
    }


@router.get("/upload/status/{task_id}")
async def get_upload_status(
    task_id: str,
    caller: Annotated[User | Agent, Depends(require_user_or_access_key)],
):
    """Get the status of a background document upload/processing task.

    Args:
        task_id: The task ID returned from the upload endpoint
        caller: The user, or the agent whose access key was sent. Tasks for
            agents the caller cannot reach are reported as not found.

    Returns:
        dict: Status information about the upload task

    Raises:
        HTTPException: If task not found
    """
    if isinstance(caller, User):
        visible_agents = set(caller.owned_agents) | set(caller.collaborating_agents)
    else:
        visible_agents = {caller.id}
    entry = progress_dao.get_upload_task(task_id)
    if entry is not None and entry.get("agent_id") in visible_agents:
        return {
            "task_id": task_id,
            "filename": entry.get("filename"),
            "agent_id": entry.get("agent_id"),
            "status": entry.get("status"),
            "progress_percent": entry.get("progress_percent", 0),
            "message": entry.get("message"),
            "document_id": entry.get("document_id"),
            "started_at": entry.get("started_at"),
            "completed_at": entry.get("completed_at"),
        }

    raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found")


@router.get("/documents/agent")
def get_documents_for_agent(
    agent_id: str,
    authorize: Annotated[str | None, Depends(get_auth)] = None,
):
    """Retrieve all documents associated with a specific agent.

    This endpoint returns metadata for all documents that belong to the agent,
    including document IDs, names, and timestamps.

    Args:
        agent_id: Unique identifier of the agent
        authorize (Annotated[AuthJWT, Depends()]): Jwt token object

    Returns:
        dict: List of documents with their metadata

    Raises:
        HTTPException: If agent not found or retrieval fails
    """
    if os.getenv("DISABLE_AUTH", "").lower() != "true" and authorize is not None:
        auth_service.auth(authorize, agent_id)

    # Verify agent exists
    agent = agent_dao.get_agent_by_id(agent_id)

    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    try:
        # Fetch all documents for this agent
        document_dao = get_document_dao()
        documents = document_dao.get_by_agent_id(agent_id)

        # Convert to response format
        document_list = []
        for doc in documents:
            try:
                # Format size in a human-readable way
                size_bytes = getattr(doc, "size_bytes", 0)
                if size_bytes < 1024:
                    size_str = f"{size_bytes} B"
                elif size_bytes < 1024 * 1024:
                    size_str = f"{size_bytes / 1024:.2f} KB"
                elif size_bytes < 1024 * 1024 * 1024:
                    size_str = f"{size_bytes / (1024 * 1024):.2f} MB"
                else:
                    size_str = f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"

                document_list.append(
                    {
                        "id": doc.id,
                        "name": doc.name,
                        "size": size_str,
                        "size_bytes": size_bytes,
                        "kind": doc.kind,
                        "created_at": doc.created_at.isoformat()
                        if doc.created_at
                        else None,
                        "updated_at": doc.updated_at.isoformat()
                        if doc.updated_at
                        else None,
                    }
                )

            except AttributeError as attr_err:
                logger.error(f"Document missing required field: {attr_err}, doc: {doc}")
                # Skip this document and continue with others
                continue

        logger.info(f"Retrieved {len(document_list)} documents for agent '{agent_id}'")

        return {
            "agent_id": agent_id,
            "document_count": len(document_list),
            "documents": document_list,
        }

    except Exception as e:
        logger.error(f"Error retrieving documents for agent '{agent_id}': {e}")
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.delete("/documents/")
def delete_document(
    document_id: str,
    agent_id: str,
    authorize: Annotated[str | None, Depends(get_auth)] = None,
):
    """Delete a document and all its associated context chunks.

    This endpoint permanently removes a document and cascades the deletion
    to all context chunks associated with it. It also removes the document ID
    from all agent roles' document_access lists.

    Args:
        document_id: Unique identifier of the document to delete
        agent_id: id of agent
        authorize (Annotated[AuthJWT, Depends()]): Jwt token object

    Returns:
        dict: Success message with deletion details

    Raises:
        HTTPException: If document not found or deletion fails
    """
    if os.getenv("DISABLE_AUTH", "").lower() != "true" and authorize is not None:
        auth_service.auth(authorize, agent_id)
    try:
        document_dao = get_document_dao()

        # Check if document exists first
        document = document_dao.get_by_id(document_id)
        if not document:
            raise HTTPException(
                status_code=404, detail=f"Document '{document_id}' not found"
            )

        # Get the agent that owns this document
        agent = agent_dao.get_agent_by_id(document.agent_id)
        if agent.id != agent_id:
            # The document belongs to another agent: for this agent it does not exist.
            # Not 401, which clients read as "not logged in".
            raise HTTPException(
                status_code=404,
                detail=f"Document '{document_id}' not found for agent '{agent_id}'",
            )

        if agent:
            updated = False
            for role in agent.roles:
                if document_id in role.document_access:
                    role.document_access.remove(document_id)
                    updated = True

            if updated:
                agent_dao.add_agent(agent)  # This updates the existing agent
                logger.info(
                    f"Removed document '{document_id}' from agent '{agent.id}' roles"
                )
            else:
                logger.info(
                    f"Document '{document_id}' not found in any roles of agent '{agent.id}'"
                )

        # Delete the document (this also deletes associated contexts)
        success = document_dao.delete(document_id)

        if success:
            logger.info(f"Successfully deleted document '{document_id}'")
            return {
                "message": "Document deleted successfully",
                "document_id": document_id,
                "document_name": document.name,
                "removed_from_roles": updated if agent else False,
            }
        else:
            raise HTTPException(
                status_code=500, detail=f"Failed to delete document '{document_id}'"
            )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting document '{document_id}': {e}")
        raise HTTPException(status_code=500, detail=str(e)) from e
