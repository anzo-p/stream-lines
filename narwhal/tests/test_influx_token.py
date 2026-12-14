import json
from unittest.mock import Mock

import pytest

from narwhal.sources.influx import client


@pytest.fixture
def secrets(monkeypatch: pytest.MonkeyPatch) -> Mock:
    secrets = Mock()
    secrets.get_secret_value.return_value = {
        "SecretString": json.dumps({"influxdb.token": "from-aws"})
    }
    monkeypatch.setenv("AWS_REGION", "eu-north-1")
    monkeypatch.setattr(client.boto3, "client", Mock(return_value=secrets))
    return secrets


def test_uses_the_token_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, secrets: Mock
) -> None:
    monkeypatch.setenv("INFLUXDB_TOKEN", "local")

    assert client._get_token("some/secret", "influxdb.token") == "local"
    secrets.get_secret_value.assert_not_called()


@pytest.mark.parametrize("unset", [None, ""])
def test_fetches_the_token_from_aws_without_one_in_the_environment(
    monkeypatch: pytest.MonkeyPatch, secrets: Mock, unset: str | None
) -> None:
    if unset is None:
        monkeypatch.delenv("INFLUXDB_TOKEN", raising=False)
    else:
        monkeypatch.setenv("INFLUXDB_TOKEN", unset)

    assert client._get_token("some/secret", "influxdb.token") == "from-aws"
