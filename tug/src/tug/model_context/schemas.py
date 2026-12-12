from collections.abc import Iterable

QUERY_ATHENA_INPUT = {
    "type": "object",
    "properties": {"sql": {"type": "string"}},
    "required": ["sql"],
    "additionalProperties": False,
}

_QUERY_ERROR = {
    "properties": {"error": {"type": "string"}, "query_id": {"type": "string"}},
    "required": ["error"],
    "additionalProperties": False,
}

QUERY_ATHENA_OUTPUT = {
    "type": "object",
    "oneOf": [
        {
            "properties": {
                "columns": {"type": "array", "items": {"type": "string"}},
                "rows": {
                    "type": "array",
                    "description": "Rows in column order. Cells are strings or null.",
                    "items": {"type": "array", "items": {"type": ["string", "null"]}},
                },
                "truncated": {"type": "boolean"},
                "query_id": {"type": "string"},
            },
            "required": ["columns", "rows", "truncated", "query_id"],
            "additionalProperties": False,
        },
        _QUERY_ERROR,
    ],
}

LATEST_VWAP_INPUT = {
    "type": "object",
    "properties": {"ticker": {"type": "string"}},
    "required": ["ticker"],
    "additionalProperties": False,
}

LATEST_VWAP_OUTPUT = {
    "type": "object",
    "oneOf": [
        {
            "properties": {
                "ticker": {"type": "string"},
                "query_id": {"type": "string"},
                "status": {"enum": ["found", "no_bar", "missing_vwap", "conflicting_vwap"]},
                "bar_start_utc": {"type": ["string", "null"]},
                "vwap": {"type": ["string", "null"]},
            },
            "required": ["ticker", "query_id", "status", "bar_start_utc", "vwap"],
            "additionalProperties": False,
        },
        _QUERY_ERROR,
    ],
}


RUN_PYTHON_INPUT = {
    "type": "object",
    "properties": {
        "code": {"type": "string"},
        "query_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 2},
    },
    "required": ["code", "query_ids"],
    "additionalProperties": False,
}

RUN_PYTHON_OUTPUT = {
    "type": "object",
    "oneOf": [
        {
            "properties": {
                "output": {"type": "string"},
                "truncated": {"type": "boolean"},
                "error": {"type": "string"},
            },
            "required": ["output", "truncated"],
            "additionalProperties": False,
        },
        {
            "properties": {"error": {"type": "string"}},
            "required": ["error"],
            "additionalProperties": False,
        },
    ],
}


def describe_columns(columns: Iterable[tuple[str, str]]) -> str:
    return ", ".join(f"{name} {type_name}" for name, type_name in columns)
