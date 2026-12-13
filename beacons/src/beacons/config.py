"""Application configuration loading."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class AwsConfig:
    """AWS settings needed by the ingestion job."""

    region: str
    s3_bucket: str
    s3_prefix: str
    parquet_prefix: str = "parquet"


@dataclass(frozen=True)
class AlphaVantageConfig:
    """Alpha Vantage API settings."""

    base_url: str = "https://www.alphavantage.co/query"
    request_delay_seconds: float = 15.0
    random_companies_per_run: int = 6


@dataclass(frozen=True)
class AppConfig:
    """Top-level application configuration."""

    aws: AwsConfig
    alphavantage: AlphaVantageConfig


class ConfigError(ValueError):
    """Raised when configuration is missing or invalid."""


def load_config(path: str | Path) -> AppConfig:
    """Load and validate application configuration from a YAML file."""

    config_path = Path(path)
    with config_path.open("r", encoding="utf-8") as config_file:
        raw_config = yaml.safe_load(config_file)

    if not isinstance(raw_config, dict):
        raise ConfigError("Configuration root must be a mapping.")

    return _parse_app_config(raw_config)


def _parse_app_config(raw_config: dict[str, Any]) -> AppConfig:
    aws = _required_mapping(raw_config, "aws")
    alphavantage = _optional_mapping(raw_config, "alphavantage")

    return AppConfig(
        aws=AwsConfig(
            region=_required_string(aws, "region"),
            s3_bucket=_required_string(aws, "s3_bucket"),
            s3_prefix=_required_string(aws, "s3_prefix").strip("/"),
            parquet_prefix=_optional_string(
                aws, "parquet_prefix", default=AwsConfig.parquet_prefix
            ).strip("/"),
        ),
        alphavantage=AlphaVantageConfig(
            base_url=_optional_string(
                alphavantage,
                "base_url",
                default=AlphaVantageConfig.base_url,
            ),
            request_delay_seconds=_optional_float(
                alphavantage,
                "request_delay_seconds",
                default=AlphaVantageConfig.request_delay_seconds,
            ),
            random_companies_per_run=_optional_positive_int(
                alphavantage,
                "random_companies_per_run",
                default=AlphaVantageConfig.random_companies_per_run,
            ),
        ),
    )


def _required_mapping(config: dict[str, Any], key: str) -> dict[str, Any]:
    value = config.get(key)
    if not isinstance(value, dict):
        raise ConfigError(f"Missing or invalid mapping: {key}.")
    return value


def _optional_mapping(config: dict[str, Any], key: str) -> dict[str, Any]:
    value = config.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError(f"Invalid mapping: {key}.")
    return value


def _required_string(config: dict[str, Any], key: str) -> str:
    value = config.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"Missing or invalid string: {key}.")
    return value.strip()


def _optional_string(config: dict[str, Any], key: str, *, default: str) -> str:
    value = config.get(key, default)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"Invalid string: {key}.")
    return value.strip()


def _optional_float(config: dict[str, Any], key: str, *, default: float) -> float:
    value = config.get(key, default)
    if not isinstance(value, int | float) or value < 0:
        raise ConfigError(f"Invalid non-negative number: {key}.")
    return float(value)


def _optional_positive_int(config: dict[str, Any], key: str, *, default: int) -> int:
    value = config.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ConfigError(f"Invalid positive whole number: {key}.")
    return value
