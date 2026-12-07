QUERY_BARS_INPUT = {
    "type": "object",
    "properties": {"sql": {"type": "string"}},
    "required": ["sql"],
    "additionalProperties": False,
}

LATEST_VWAP_INPUT = {
    "type": "object",
    "properties": {"ticker": {"type": "string"}},
    "required": ["ticker"],
    "additionalProperties": False,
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


def describe_columns(columns):
    return ", ".join(f"{name} {type_name}" for name, type_name in columns)
