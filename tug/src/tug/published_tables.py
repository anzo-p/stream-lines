from threading import Lock
from time import monotonic
from typing import Any

from .aws.glue import get_tables
from .invocation import Invocation
from .model_context.catalog import Catalog
from .model_context.partitions import Partitions
from .model_context.publication import published_partitions

# Glue changes only when a service publishes, so a read serves the requests of a few minutes.
MAX_AGE_SECONDS = 300


class PublishedTables:
    """What Glue publishes of the catalog's tables, shared by the requests of a few minutes."""

    def __init__(self, glue: Any, catalog: Catalog) -> None:
        self._glue = glue
        self._catalog = catalog
        self._partitions: dict[str, Partitions] = {}
        self._read_at: float | None = None
        self._lock = Lock()

    def partitions(self, invocation: Invocation) -> dict[str, Partitions]:
        """Partitions by table name, read again once older than MAX_AGE_SECONDS. Raises
        CatalogMismatch when Glue disagrees with the protocol, and then keeps nothing."""
        with self._lock:
            if self._read_at is None or monotonic() - self._read_at >= MAX_AGE_SECONDS:
                with invocation.measure("glue"):
                    names = [table.name for table in self._catalog.tables]
                    glue_tables = get_tables(self._glue, self._catalog.database, names)
                self._partitions = published_partitions(self._catalog, glue_tables)
                self._read_at = monotonic()
            return self._partitions
