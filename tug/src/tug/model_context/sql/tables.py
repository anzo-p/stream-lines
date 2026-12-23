"""Run queries over the catalog tables through a supplied SQL executor."""

from collections.abc import Callable, Mapping
from typing import TypeVar

from ..catalog import Catalog
from ..partitions import Partitions
from .guard import read_only_sql

# What the model sees of a result. Python gets all of it.
MAX_SHOWN_ROWS = 100
MAX_SHOWN_BYTES = 24_000

_Result = TypeVar("_Result")


class AthenaTables:
    def __init__(self, catalog: Catalog) -> None:
        self.catalog = catalog

    def query(
        self,
        sql: object,
        *,
        execute: Callable[..., _Result],
        published: Mapping[str, Partitions] | None = None,
    ) -> _Result:
        validated_sql = read_only_sql(sql, self.catalog, published)
        return execute(
            validated_sql,
            database=self.catalog.database,
            catalog=self.catalog.catalog,
            max_shown_rows=MAX_SHOWN_ROWS,
            max_shown_bytes=MAX_SHOWN_BYTES,
        )
