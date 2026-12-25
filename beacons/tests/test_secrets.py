from unittest.mock import Mock

from beacons.secrets import ALPHAVANTAGE_API_KEY_PARAMETER, get_alphavantage_api_key


def test_api_key_is_read_decrypted_from_its_parameter() -> None:
    session = Mock()
    parameters = session.client.return_value
    parameters.get_parameter.return_value = {"Parameter": {"Value": " abc123 "}}

    assert get_alphavantage_api_key(session) == "abc123"
    session.client.assert_called_once_with("ssm")
    parameters.get_parameter.assert_called_once_with(
        Name=ALPHAVANTAGE_API_KEY_PARAMETER, WithDecryption=True
    )
