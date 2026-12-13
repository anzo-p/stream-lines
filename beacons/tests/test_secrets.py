import json
import traceback

import pytest

from beacons.secrets import SecretError, parse_api_key


def test_api_key_is_read_from_its_field() -> None:
    secret = json.dumps({"alpha-vantage.authentication.api-key": " abc123 ", "other": "x"})

    assert parse_api_key(secret) == "abc123"


@pytest.mark.parametrize(
    "secret",
    [
        "TOPSECRET",
        '"TOPSECRET"',
        '{"api_key": "TOPSECRET"}',
        '{"alpha-vantage.authentication.api-key": "", "other": "TOPSECRET"}',
        '{"alpha-vantage.authentication.api-key": ["TOPSECRET"]}',
    ],
)
def test_unusable_secret_is_rejected_without_exposing_it(secret: str) -> None:
    with pytest.raises(SecretError) as caught:
        parse_api_key(secret)

    assert "TOPSECRET" not in "".join(traceback.format_exception(caught.value))
