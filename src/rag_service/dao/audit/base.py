"""Abstract interface for the append-only admin audit log."""

from abc import ABC, abstractmethod

from src.models.admin import AuditEntry


class AuditDAO(ABC):
    """Storage for audit entries. Entries can be added and read, never changed."""

    @abstractmethod
    def add_entry(self, entry: AuditEntry) -> AuditEntry:
        """Store an entry and return it with its ``id`` set."""

    @abstractmethod
    def list_entries(
        self,
        actor_id: str | None = None,
        action: str | None = None,
        target_id: str | None = None,
        skip: int = 0,
        limit: int = 50,
    ) -> tuple[list[AuditEntry], int]:
        """Matching entries, newest first, and the total before paging."""
