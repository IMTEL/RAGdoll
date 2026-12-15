"""Re-embed an agent's stored chunks with the agent's current embedding model.

Every chunk of an agent's documents is stored with its text and the embedding it got at
upload. When the agent's embedding model changes, those embeddings no longer match: new
questions are embedded with the new model (often of another size), and retrieval fails
with IndexDimensionMismatchError until the documents are uploaded again.

This recomputes every chunk's embedding from its stored text instead, so no files are
needed. All new embeddings are computed before anything is written: if the provider fails
part way (a bad key, a quota), the chunks and the index stay exactly as they were. Then the
rows are updated and the agent's FAISS index is rebuilt from them (the new
files are swapped in atomically).
"""

import logging
from collections.abc import Callable

from src.rag_service.dao.context.faiss_vector_store import FAISSVectorStoreManager
from src.rag_service.embeddings import create_embeddings_model


logger = logging.getLogger(__name__)

# Progress, as reported to the upload task: computing embeddings runs from START to WRITE,
# writing and rebuilding the index from WRITE to 100.
_PROGRESS_START = 5
_PROGRESS_WRITE = 90


class NothingToReembedError(ValueError):
    """The agent has no stored chunks."""


def reembed_agent(
    agent_id: str,
    embedding_model: str,
    embedding_api_key: str | None,
    context_collection,
    progress: Callable[[int, str], None] | None = None,
    vector_store_manager: FAISSVectorStoreManager | None = None,
) -> int:
    """Recompute and store every chunk's embedding for `agent_id`; returns the chunk count.

    Raises:
        NothingToReembedError: the agent has no chunks with text.
        EmbeddingAPIError, EmbeddingError: the provider failed. Nothing was changed.
        FAISSIndexError: rebuilding the index failed. The rows already hold the new
            embeddings; running this again (or scripts/rebuild_faiss_index.py) finishes it.
    """
    report = progress or (lambda _percent, _message: None)
    rows = list(
        context_collection.find(
            {"agent_id": agent_id, "text": {"$type": "string", "$ne": ""}},
            {"_id": 1, "text": 1},
        )
    )
    if not rows:
        raise NothingToReembedError(f"Agent '{agent_id}' has no stored chunks")

    model = create_embeddings_model(embedding_model, embedding_api_key)
    total = len(rows)
    report(_PROGRESS_START, f"Embedding {total} chunks with {embedding_model}...")

    embeddings = []
    span = _PROGRESS_WRITE - _PROGRESS_START
    for done, row in enumerate(rows, start=1):
        embedding = model.get_embedding(row["text"], task="document")
        if not embedding:
            raise ValueError(f"{embedding_model} returned an empty embedding")
        embeddings.append((row["_id"], embedding))
        if done == total or done % 10 == 0:
            report(
                _PROGRESS_START + span * done // total,
                f"Embedded {done} of {total} chunks",
            )

    # Only now, with every chunk embedded, is anything written.
    report(_PROGRESS_WRITE, "Saving the new embeddings...")
    for row_id, embedding in embeddings:
        context_collection.update_one(
            {"_id": row_id},
            {"$set": {"embedding": embedding, "embedding_model": embedding_model}},
        )

    report(95, "Rebuilding the search index...")
    manager = vector_store_manager or FAISSVectorStoreManager()
    count = manager.rebuild_index(agent_id, context_collection)
    logger.info(
        f"Re-embedded {total} chunks of agent '{agent_id}' with {embedding_model}; "
        f"index holds {count} vectors"
    )
    return total
