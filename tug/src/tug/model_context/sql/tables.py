"""Run queries over the catalog tables through a supplied SQL executor."""

from collections.abc import Callable, Mapping
from typing import Any

from ..catalog import Catalog
from ..partitions import Partitions
from .guard import MAX_ROWS, read_only_sql

MAX_RESULT_BYTES = 24_000


class AthenaTables:
    def __init__(self, catalog: Catalog) -> None:
        self.catalog = catalog

    def query(
        self,
        sql: object,
        *,
        execute: Callable[..., dict[str, Any]],
        published: Mapping[str, Partitions] | None = None,
    ) -> dict[str, Any]:
        validated_sql = read_only_sql(sql, self.catalog, published)
        return execute(
            validated_sql,
            database=self.catalog.database,
            catalog=self.catalog.catalog,
            max_rows=MAX_ROWS,
            max_result_bytes=MAX_RESULT_BYTES,
        )
