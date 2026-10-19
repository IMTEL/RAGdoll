"""In-memory AuditDAO for tests."""

import uuid

from src.models.admin import AuditEntry
from src.rag_service.dao.audit.base import AuditDAO
from src.utils import singleton


@singleton
class MockAuditDAO(AuditDAO):
    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    def add_entry(self, entry: AuditEntry) -> AuditEntry:
        saved = entry.model_copy(update={"id": str(uuid.uuid4())})
        self.entries.append(saved)
        return saved

    def list_entries(
        self,
        actor_id: str | None = None,
        action: str | None = None,
        target_id: str | None = None,
        skip: int = 0,
        limit: int = 50,
    ) -> tuple[list[AuditEntry], int]:
        matching = [
            (i, e)
            for i, e in enumerate(self.entries)
            if (actor_id is None or e.actor_id == actor_id)
            and (action is None or e.action == action)
            and (target_id is None or e.target_id == target_id)
        ]
        # Newest first; later inserts first among equal timestamps.
        matching.sort(key=lambda pair: (pair[1].timestamp, pair[0]), reverse=True)
        entries = [e for _, e in matching]
        return entries[skip : skip + limit], len(entries)
