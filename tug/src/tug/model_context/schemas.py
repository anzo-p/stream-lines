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
                "truncation_note": {"type": "string"},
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
