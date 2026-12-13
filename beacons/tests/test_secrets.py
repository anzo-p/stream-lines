import base64

import pytest

from beacons.secrets import SecretError, parse_api_key_secret


def test_parse_plain_text_secret() -> None:
    assert parse_api_key_secret({"SecretString": " abc123 "}) == "abc123"


def test_parse_json_secret() -> None:
    assert parse_api_key_secret({"SecretString": '{"api_key": "abc123"}'}) == "abc123"


def test_parse_binary_secret() -> None:
    encoded_secret = base64.b64encode(b"abc123")

    assert parse_api_key_secret({"SecretBinary": encoded_secret}) == "abc123"


def test_parse_json_secret_rejects_missing_key() -> None:
    with pytest.raises(SecretError, match="api_key"):
        parse_api_key_secret({"SecretString": '{"other": "abc123"}'})
