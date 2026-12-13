import pytest

from beacons.config import Config, ConfigError, load_config


def test_settings_are_read_from_the_environment() -> None:
    environment = {"AWS_REGION": "eu-north-1", "S3_DATA_BUCKET": " my-bucket ", "OTHER": "x"}

    assert load_config(environment) == Config(region="eu-north-1", bucket="my-bucket")


def test_every_missing_setting_is_named() -> None:
    with pytest.raises(ConfigError, match="Set AWS_REGION and S3_DATA_BUCKET"):
        load_config({"AWS_REGION": " "})
