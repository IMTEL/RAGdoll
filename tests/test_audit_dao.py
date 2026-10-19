"""Audit DAO: round trip, ordering, filters, paging and the Mongo index."""

from datetime import UTC, datetime, timedelta

import mongomock
import pytest

from src.models.admin import AuditEntry
from src.rag_service.dao.audit import mongodb_audit_dao
from src.rag_service.dao.audit.mongodb_audit_dao import MongoDBAuditDAO
from tests.mocks.mock_audit_dao import MockAuditDAO


@pytest.fixture(params=["mock", "mongo"])
def dao(request, monkeypatch):
    if request.param == "mock":
        d = MockAuditDAO()
        d.entries.clear()
        return d
    client = mongomock.MongoClient()
    monkeypatch.setattr(mongodb_audit_dao, "MongoClient", lambda *a, **k: client)
    d = MongoDBAuditDAO()
    d.collection.delete_many({})
    return d


def _entry(minutes=0, **overrides) -> AuditEntry:
    base = {
        "timestamp": datetime(2026, 10, 1, tzinfo=UTC) + timedelta(minutes=minutes),
        "actor_id": "admin1",
        "actor_email": "a@example.com",
        "action": "agent.disable",
        "target_type": "agent",
        "target_id": "agent1",
        "target_name": "Agent One",
        "summary": "Disabled agent",
    }
    base.update(overrides)
    return AuditEntry(**base)


def test_round_trip_gives_id_and_aware_utc(dao):
    saved = dao.add_entry(_entry())
    assert saved.id
    items, total = dao.list_entries()
    assert total == 1
    assert items[0].id == saved.id
    assert items[0].timestamp.tzinfo is not None
    assert items[0].timestamp == datetime(2026, 10, 1, tzinfo=UTC)
    assert items[0].outcome == "success"
    assert items[0].self_action is False


def test_newest_first(dao):
    for m in (5, 1, 9):
        dao.add_entry(_entry(minutes=m, summary=f"m{m}"))
    items, _ = dao.list_entries()
    assert [i.summary for i in items] == ["m9", "m5", "m1"]


def test_filters(dao):
    dao.add_entry(_entry(1))
    dao.add_entry(
        _entry(
            2,
            actor_id="admin2",
            action="user.disable",
            target_type="user",
            target_id="u1",
        )
    )
    dao.add_entry(_entry(3, target_id="agent2"))
    assert dao.list_entries(actor_id="admin2")[1] == 1
    assert dao.list_entries(action="agent.disable")[1] == 2
    assert dao.list_entries(target_id="agent2")[1] == 1
    assert dao.list_entries(actor_id="admin1", action="user.disable")[1] == 0


def test_paging_total_is_before_paging(dao):
    for m in range(5):
        dao.add_entry(_entry(m, summary=f"m{m}"))
    items, total = dao.list_entries(skip=1, limit=2)
    assert total == 5
    assert [i.summary for i in items] == ["m3", "m2"]


def test_mongo_dao_creates_timestamp_index(monkeypatch):
    client = mongomock.MongoClient()
    monkeypatch.setattr(mongodb_audit_dao, "MongoClient", lambda *a, **k: client)
    d = MongoDBAuditDAO()
    info = d.collection.index_information()
    assert any(v["key"] == [("timestamp", -1)] for v in info.values())
