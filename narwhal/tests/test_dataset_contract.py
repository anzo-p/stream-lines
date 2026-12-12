"""Checks narwhal's Influx queries against protocol/json-schema/datasets.json."""

import json
import re
from pathlib import Path

import pytest

from narwhal.sources.influx.market_data import drawdown, index_data, members, vix, volume

DATASETS = Path(__file__).resolve().parents[2] / "protocol" / "json-schema" / "datasets.json"

# The training data queries read narwhal's own output and are left out.
QUERIES = {
    "drawdown": drawdown._flux("bucket"),
    "index_data": index_data._flux("bucket", 10),
    "members": members._flux("bucket"),
    "vix": vix._flux("bucket"),
    "volume": volume._flux("bucket", 10),
}

# Measurements narwhal reads that the protocol does not describe yet.
NOT_IN_PROTOCOL = {"drawdown-analysis", "vix-daily"}

_MEASUREMENT = re.compile(r'r(?:\._measurement|\["_measurement"\])\s*==\s*"([^"]+)"')
_FIELD_EQUALS = re.compile(r'r(?:\._field|\["_field"\])\s*==\s*"([^"]+)"')
_FIELD_IN_SET = re.compile(r'contains\(value:\s*r(?:\._field|\["_field"\]),\s*set:\s*\[([^\]]*)\]')
_QUOTED = re.compile(r'"([^"]+)"')


def _protocol_fields() -> dict[str, set[str]]:
    """Measurement -> Influx field names."""
    registry = json.loads(DATASETS.read_text())
    mappings = registry["influxMappings"]
    return {
        d["influx"]["measurement"]: {
            f["name"] for f in mappings[d["influx"]["mapping"]]["fields"].values()
        }
        for d in registry["datasets"].values()
        if "influx" in d
    }


PROTOCOL = _protocol_fields()


def _measurements(query: str) -> set[str]:
    return set(_MEASUREMENT.findall(query))


def _fields(query: str) -> set[str]:
    in_sets = (_QUOTED.findall(s) for s in _FIELD_IN_SET.findall(query))
    return set(_FIELD_EQUALS.findall(query)).union(*in_sets)


@pytest.mark.parametrize("name", QUERIES)
def test_query_reads_known_measurements(name: str) -> None:
    used = _measurements(QUERIES[name])
    assert used, f"{name}: no measurement found in the query"
    unknown = used - PROTOCOL.keys() - NOT_IN_PROTOCOL
    assert not unknown, f"{name}: {unknown} not in datasets.json"


@pytest.mark.parametrize("name", QUERIES)
def test_query_reads_fields_the_protocol_maps(name: str) -> None:
    query = QUERIES[name]
    for measurement in _measurements(query) & PROTOCOL.keys():
        used = _fields(query)
        assert used, f"{name}: no field found in the query"
        missing = used - PROTOCOL[measurement]
        assert not missing, f"{name}: {missing} not mapped for {measurement}"


def test_not_in_protocol_is_current() -> None:
    added = NOT_IN_PROTOCOL & PROTOCOL.keys()
    assert not added, f"{added} now in datasets.json: remove from NOT_IN_PROTOCOL"
