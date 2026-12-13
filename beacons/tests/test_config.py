from pathlib import Path

import pytest

from beacons.config import ConfigError, load_config


def test_load_config_parses_yaml(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
aws:
  region: eu-north-1
  secret_id: alphavantage/api-key
  s3_bucket: market-data
  s3_prefix: /alphavantage/
  glue_database: market_data
alphavantage:
  request_delay_seconds: 12
""",
        encoding="utf-8",
    )

    config = load_config(config_path)

    assert config.aws.region == "eu-north-1"
    assert config.aws.s3_prefix == "alphavantage"
    assert config.alphavantage.base_url == "https://www.alphavantage.co/query"
    assert config.alphavantage.request_delay_seconds == 12


def test_load_config_rejects_missing_bucket(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
aws:
  region: eu-north-1
  secret_id: alphavantage/api-key
  s3_prefix: alphavantage
  glue_database: market_data
""",
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="s3_bucket"):
        load_config(config_path)
