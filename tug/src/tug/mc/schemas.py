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


def describe_columns(columns):
    return ", ".join(f"{name} {type_name}" for name, type_name in columns)
