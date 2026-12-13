import json
import shutil
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from beacons.datasets import JSON_SCHEMA_DIRECTORY

Change = Callable[[dict[str, Any], dict[str, Any]], None]


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keeps tests away from AWS and Alpha Vantage, also when the real settings are loaded."""

    def refuse(*_: Any) -> None:
        raise AssertionError("A test tried to use the network.")

    monkeypatch.setattr(socket.socket, "connect", refuse)


@pytest.fixture
def changed_protocol(tmp_path: Path) -> Callable[[Change], Path]:
    """Copies protocol/json-schema with a change to the income statements, as entry and schema."""

    def copy(change: Change) -> Path:
        directory = tmp_path / "json-schema"
        shutil.copytree(JSON_SCHEMA_DIRECTORY, directory)
        registry_path = directory / "datasets.json"
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
        entry = registry["datasets"]["company-income-statements"]
        schema_path = directory / entry["schema"]
        schema = json.loads(schema_path.read_text(encoding="utf-8"))

        change(entry, schema)
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        registry_path.write_text(json.dumps(registry), encoding="utf-8")
        return directory

    return copy
