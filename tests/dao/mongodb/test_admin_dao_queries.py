"""MongoDB DAO queries used by the admin views (run against mongomock)."""

import uuid

from src.models.users.user import User
from src.rag_service.dao.context.mongodb_context_dao import MongoDBContextDAO
from src.rag_service.dao.user.mongodb_user_dao import MongoDBUserDao


def test_count_chunks_by_document():
    dao = MongoDBContextDAO()
    agent_id = f"agent-{uuid.uuid4().hex}"
    rows = [
        {"agent_id": agent_id, "document_id": "d1", "chunk_id": "1", "text": "t"},
        {"agent_id": agent_id, "document_id": "d1", "chunk_id": "2", "text": "t"},
        {"agent_id": agent_id, "document_id": "d2", "chunk_id": "3", "text": "t"},
        {"agent_id": "other", "document_id": "d1", "chunk_id": "4", "text": "t"},
    ]
    dao.collection.insert_many(rows)
    try:
        assert dao.count_chunks_by_document(agent_id) == {"d1": 2, "d2": 1}
        assert dao.count_chunks_by_document(f"none-{agent_id}") == {}
    finally:
        dao.collection.delete_many({"agent_id": {"$in": [agent_id, "other"]}})


def test_list_users_search_and_paging():
    dao = MongoDBUserDao()
    tag = uuid.uuid4().hex
    created = [
        dao.set_user(
            User(
                auth_provider="test",
                provider_user_id=f"{tag}-{i}",
                name=name,
                email=email,
            )
        )
        for i, (name, email) in enumerate(
            [
                (f"Bob {tag}", "bob@x.io"),
                ("Alice", f"alice-{tag}@X.IO"),
                ("Carol", "carol@x.io"),
            ]
        )
    ]
    try:
        users, total = dao.list_users(tag.upper(), 0, 10)
        assert total == 2
        assert [u.id for u in users] == [created[0].id, created[1].id]

        users, total = dao.list_users(tag, 1, 1)
        assert total == 2 and [u.id for u in users] == [created[1].id]

        users, total = dao.list_users(None, 0, 1000)
        assert {u.id for u in created} <= {u.id for u in users}
        assert total >= 3
    finally:
        dao.collection.delete_many({"id": {"$in": [u.id for u in created]}})
