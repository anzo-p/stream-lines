"""Settings from the environment, under the same names as in the other services."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    """Where Beacons runs and keeps its files."""

    region: str
    bucket: str


class ConfigError(ValueError):
    """Raised when configuration is missing or invalid."""


def load_config(environment: Mapping[str, str] = os.environ) -> Config:
    """Read the settings. Fails naming every variable that is not set."""

    names = ("AWS_REGION", "S3_DATA_BUCKET")
    values = [environment.get(name, "").strip() for name in names]
    if missing := [name for name, value in zip(names, values, strict=True) if not value]:
        raise ConfigError(f"Set {' and '.join(missing)} in the environment.")
    return Config(*values)
