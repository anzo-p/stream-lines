from collections.abc import Iterable
from typing import Any

from botocore.exceptions import ClientError


def get_tables(
    client: Any, database: str, names: Iterable[str]
) -> dict[str, dict[str, Any] | None]:
    """Each named Glue table, or None when Glue has no such table."""
    tables: dict[str, dict[str, Any] | None] = {}
    for name in names:
        try:
            tables[name] = client.get_table(DatabaseName=database, Name=name)["Table"]
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != "EntityNotFoundException":
                raise
            tables[name] = None
    return tables
