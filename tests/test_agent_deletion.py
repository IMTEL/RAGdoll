"""delete_agent_completely removes everything stored for an agent.

Documents, chunks, vectors, progress and memberships go with it
(Task 5, Review Focus 4).
"""

import numpy as np
import pytest

from src.models.rag.models import Document
from src.models.users.user import User
from src.rag_service.context import Context
from src.rag_service.dao.context import faiss_vector_store
from src.rag_service.dao.context.faiss_vector_store import (
    FAISSVectorStoreManager,
    get_index_path,
    get_metadata_path,
)
from src.rag_service.dao.factory import get_document_dao
from src.services import agent_deletion
from tests.endpoints.conftest import sample_agent
from tests.mocks.mock_agent_dao import MockAgentDAO
from tests.mocks.mock_user_dao import MockUserDao


DIM = 8


def _vector(seed: int) -> list[float]:
    vec = np.random.default_rng(seed).standard_normal(DIM)
    return (vec / np.linalg.norm(vec)).tolist()


def seed_agent_data(document_dao, progress_dao, agent_id: str, docs: int = 2) -> None:
    """Documents with chunks and FAISS vectors, plus progress and upload rows."""
    for d in range(docs):
        doc = document_dao.create(Document(name=f"doc{d}.txt", agent_id=agent_id))
        for c in range(2):
            document_dao.context_dao.insert_context(
                doc.id,
                agent_id,
                _vector(d * 10 + c),
                Context(
                    text=f"chunk {c}",
                    document_name=doc.name,
                    document_id=doc.id,
                    chunk_id=f"{doc.id}_{c}",
                    chunk_index=c,
                    total_chunks=2,
                ),
            )
    progress_dao.add_progress(
        {"agent_id": agent_id, "session_id": "s", "task_name": "t"}
    )
    progress_dao.create_upload_task(
        {"task_id": f"up-{agent_id}", "agent_id": agent_id, "status": "done"}
    )


def assert_nothing_left(document_dao, progress_dao, agent_id: str) -> None:
    assert document_dao.get_by_agent_id(agent_id) == []
    assert (
        document_dao.context_dao.collection.count_documents({"agent_id": agent_id}) == 0
    )
    assert not get_index_path(agent_id).exists()
    assert not get_metadata_path(agent_id).exists()
    assert agent_id not in FAISSVectorStoreManager._stores
    assert progress_dao.collection.count_documents({"agent_id": agent_id}) == 0
    assert progress_dao.upload_collection.count_documents({"agent_id": agent_id}) == 0


@pytest.fixture
def env(monkeypatch, progress_store):
    agent_dao = MockAgentDAO()
    agent_dao.clear()
    user_dao = MockUserDao()
    # mongomock gives every client its own store, so share one DAO instance.
    document_dao = get_document_dao()
    monkeypatch.setattr(agent_deletion, "agent_dao", agent_dao)
    monkeypatch.setattr(agent_deletion, "user_dao", user_dao)
    monkeypatch.setattr(agent_deletion, "_document_dao", lambda: document_dao)
    yield agent_dao, user_dao, document_dao, progress_store
    agent_dao.clear()


def _user(user_dao, subject, **fields) -> User:
    return user_dao.set_user(
        User(auth_provider="mock", provider_user_id=subject, **fields)
    )


def test_deletes_everything_attached_to_the_agent(env):
    agent_dao, user_dao, document_dao, progress = env
    agent = agent_dao.add_agent(sample_agent("Doomed"))
    other = agent_dao.add_agent(sample_agent("Survivor"))
    owner = _user(user_dao, "o", owned_agents=[agent.id, other.id])
    collab = _user(user_dao, "c", collaborating_agents=[agent.id])
    seed_agent_data(document_dao, progress, agent.id)
    seed_agent_data(document_dao, progress, other.id, docs=1)
    assert get_index_path(agent.id).exists()

    assert agent_deletion.delete_agent_completely(agent.id) is True

    assert_nothing_left(document_dao, progress, agent.id)
    assert [a.name for a in agent_dao.get_agents()] == ["Survivor"]
    assert user_dao.get_user(owner.id).owned_agents == [other.id]
    assert user_dao.get_user(collab.id).collaborating_agents == []
    assert user_dao.get_users_with_agent(agent.id) == []
    # The other agent keeps its data.
    assert len(document_dao.get_by_agent_id(other.id)) == 1
    assert get_index_path(other.id).exists()
    assert progress.upload_collection.count_documents({"agent_id": other.id}) == 1


def test_agent_with_nothing_attached_is_deleted(env):
    agent_dao, _, document_dao, progress = env
    agent = agent_dao.add_agent(sample_agent("Empty"))

    assert agent_deletion.delete_agent_completely(agent.id) is True

    assert agent_dao.get_agents() == []
    assert_nothing_left(document_dao, progress, agent.id)


def test_missing_agent_returns_false(env):
    assert agent_deletion.delete_agent_completely("42") is False


def test_failing_document_delete_does_not_stop_the_rest(env, monkeypatch, caplog):
    agent_dao, _, document_dao, progress = env
    agent = agent_dao.add_agent(sample_agent("Doomed"))
    seed_agent_data(document_dao, progress, agent.id, docs=3)
    first = document_dao.get_by_agent_id(agent.id)[0].id
    real_delete = document_dao.delete

    def flaky(document_id):
        if document_id == first:
            raise RuntimeError("secret chunk text")
        return real_delete(document_id)

    monkeypatch.setattr(document_dao, "delete", flaky)

    assert agent_deletion.delete_agent_completely(agent.id) is True

    assert [d.id for d in document_dao.get_by_agent_id(agent.id)] == [first]
    assert agent_dao.get_agents() == []
    assert not get_index_path(agent.id).exists()
    assert "RuntimeError" in caplog.text
    assert "secret chunk text" not in caplog.text


def test_faiss_delete_agent_without_files_is_a_no_op():
    FAISSVectorStoreManager().delete_agent("never-indexed")
    assert not get_index_path("never-indexed").exists()


def test_faiss_delete_agent_evicts_store_and_files():
    manager = FAISSVectorStoreManager()
    manager.add_vector("a", "c1", _vector(1), "d", "doc", "text", 0, 1)
    assert get_index_path("a").exists() and get_metadata_path("a").exists()

    manager.delete_agent("a")

    assert "a" not in manager._stores
    assert not get_index_path("a").exists()
    assert not get_metadata_path("a").exists()
    assert faiss_vector_store.FAISS_INDEX_DIR.exists()


def test_progress_delete_for_agent_counts_both_collections(progress_store):
    seed_agent_data(get_document_dao(), progress_store, "p", docs=0)
    progress_store.add_progress({"agent_id": "q", "session_id": "s", "task_name": "t"})

    assert progress_store.delete_for_agent("p") == 2
    assert progress_store.delete_for_agent("p") == 0
    assert progress_store.collection.count_documents({"agent_id": "q"}) == 1


def test_mock_progress_delete_for_agent():
    from tests.mocks.mock_progress_dao import MockProgressDAO

    dao = MockProgressDAO()
    dao.progress.clear()
    dao.uploads.clear()
    dao.add_progress({"agent_id": "p", "session_id": "s", "task_name": "t"})
    dao.add_progress({"agent_id": "q", "session_id": "s", "task_name": "t"})
    dao.create_upload_task({"task_id": "u", "agent_id": "p"})

    assert dao.delete_for_agent("p") == 2
    assert [d["agent_id"] for d in dao.progress] == ["q"]
    assert dao.uploads == {}
