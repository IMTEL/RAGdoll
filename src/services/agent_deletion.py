"""Deleting an agent together with everything stored for it.

Used by the owner's ``DELETE /agents/{id}`` and the admin's
``DELETE /admin/agents/{id}``. Removes the agent's documents (with their
chunks and FAISS vectors), its FAISS files, its progress and upload entries,
its counsellor feedback, and its id from every user's owned and collaborating
agents.
"""

import logging
from functools import cache

from src.globals import agent_dao, feedback_dao, progress_dao, user_dao
from src.rag_service.dao.context.faiss_vector_store import FAISSVectorStoreManager
from src.rag_service.dao.document.base import DocumentDAO
from src.rag_service.dao.factory import get_document_dao


logger = logging.getLogger(__name__)


@cache
def _document_dao() -> DocumentDAO:
    return get_document_dao()


def remove_memberships(agent_id: str) -> None:
    """Remove the agent's id from every user's owned and collaborating agents."""
    for user in user_dao.get_users_with_agent(agent_id):
        user.owned_agents = [a for a in user.owned_agents if a != agent_id]
        user.collaborating_agents = [
            a for a in user.collaborating_agents if a != agent_id
        ]
        user_dao.set_user(user)


def _delete_documents(agent_id: str) -> None:
    """Delete each document (cascading to chunks and vectors); never raises."""
    document_dao = _document_dao()
    for document in document_dao.get_by_agent_id(agent_id):
        try:
            if not document_dao.delete(str(document.id)):
                logger.warning(
                    "Document %s of agent %s was not deleted", document.id, agent_id
                )
        except Exception as e:  # noqa: BLE001 - keep deleting the rest
            logger.error(
                "Deleting document %s of agent %s failed: %s",
                document.id,
                agent_id,
                type(e).__name__,
            )


def delete_agent_completely(agent_id: str) -> bool:
    """Delete an agent and everything stored for it.

    A failing document delete is logged and the rest continue; the agent is
    still deleted. Returns False if the agent does not exist.
    """
    agent = agent_dao.get_agent_by_id(agent_id)
    if agent is None:
        return False

    _delete_documents(agent_id)
    FAISSVectorStoreManager().delete_agent(agent_id)
    progress_dao.delete_for_agent(agent_id)
    feedback_dao.delete_by_agent(agent_id)
    remove_memberships(agent_id)
    agent_dao.delete_agent_by_id(agent_id)
    logger.info("Deleted agent %s and its data", agent_id)
    return True
