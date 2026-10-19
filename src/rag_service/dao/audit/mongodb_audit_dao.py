"""MongoDB implementation of AuditDAO (collection ``audit_log`` by default)."""

import logging

from pymongo import DESCENDING, MongoClient

from src.config import Config
from src.models.accesskey import as_utc
from src.models.admin import AuditEntry
from src.rag_service.dao.audit.base import AuditDAO


logger = logging.getLogger(__name__)

config = Config()


class MongoDBAuditDAO(AuditDAO):
    def __init__(self):
        self.client = MongoClient(config.MONGODB_URI)
        self.db = self.client[config.MONGODB_DATABASE]
        self.collection = self.db[config.MONGODB_AUDIT_COLLECTION]
        try:
            self.collection.create_index([("timestamp", DESCENDING)])
        except Exception as e:  # noqa: BLE001
            logger.warning("Could not create audit index: %s", type(e).__name__)

    @staticmethod
    def _to_entry(doc: dict) -> AuditEntry:
        data = {k: v for k, v in doc.items() if k != "_id"}
        data["id"] = str(doc["_id"])
        data["timestamp"] = as_utc(data["timestamp"])
        return AuditEntry(**data)

    def add_entry(self, entry: AuditEntry) -> AuditEntry:
        doc = entry.model_dump(exclude={"id"})
        result = self.collection.insert_one(doc)
        return entry.model_copy(update={"id": str(result.inserted_id)})

    def list_entries(
        self,
        actor_id: str | None = None,
        action: str | None = None,
        target_id: str | None = None,
        skip: int = 0,
        limit: int = 50,
    ) -> tuple[list[AuditEntry], int]:
        query = {
            k: v
            for k, v in (
                ("actor_id", actor_id),
                ("action", action),
                ("target_id", target_id),
            )
            if v is not None
        }
        total = self.collection.count_documents(query)
        cursor = (
            self.collection.find(query)
            .sort([("timestamp", DESCENDING), ("_id", DESCENDING)])
            .skip(skip)
            .limit(limit)
        )
        return [self._to_entry(d) for d in cursor], total
