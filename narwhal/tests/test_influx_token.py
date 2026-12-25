from unittest.mock import Mock

import pytest

from narwhal.sources.influx import client


@pytest.fixture
def parameters(monkeypatch: pytest.MonkeyPatch) -> Mock:
    parameters = Mock()
    parameters.get_parameter.return_value = {"Parameter": {"Value": "from-aws"}}
    monkeypatch.setenv("AWS_REGION", "eu-north-1")
    monkeypatch.setattr(client.boto3, "client", Mock(return_value=parameters))
    return parameters


def test_uses_the_token_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, parameters: Mock
) -> None:
    monkeypatch.setenv("INFLUXDB_TOKEN", "local")

    assert client._get_token("/some/parameter") == "local"
    parameters.get_parameter.assert_not_called()


@pytest.mark.parametrize("unset", [None, ""])
def test_fetches_the_token_from_aws_without_one_in_the_environment(
    monkeypatch: pytest.MonkeyPatch, parameters: Mock, unset: str | None
) -> None:
    if unset is None:
        monkeypatch.delenv("INFLUXDB_TOKEN", raising=False)
    else:
        monkeypatch.setenv("INFLUXDB_TOKEN", unset)

    assert client._get_token("/some/parameter") == "from-aws"
    parameters.get_parameter.assert_called_once_with(Name="/some/parameter", WithDecryption=True)
