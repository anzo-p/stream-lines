"""Settings that can change while Tug runs: an SSM parameter of JSON, read again once a minute.

An env setting can move in here: its variable then gives the field's default, and the parameter
overrides it.
"""

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from enum import Enum
from logging import Logger, getLogger
from threading import Lock
from time import monotonic
from typing import Any, get_type_hints

from botocore.exceptions import BotoCoreError, ClientError

from ..model_context.guidance import Guidance

LIVE_SETTINGS_MAX_AGE_SECONDS = 60


@dataclass(frozen=True)
class LiveSettings:
    """Each field is a key of the parameter's JSON, in camelCase, such as maxQueryAttempts. A field
    with an env variable in its metadata takes its default from that variable when it is set."""

    guidance: Guidance = field(default=Guidance.GUIDED, metadata={"env": "TUG_GUIDANCE"})
    max_model_turns: int = field(default=20, metadata={"env": "TUG_MAX_MODEL_TURNS", "minimum": 2})
    max_python_sessions: int = field(
        default=5, metadata={"env": "TUG_MAX_PYTHON_SESSIONS", "minimum": 1}
    )
    max_query_attempts: int = field(
        default=10, metadata={"env": "TUG_MAX_QUERY_ATTEMPTS", "minimum": 1}
    )

    def __post_init__(self) -> None:
        for setting in fields(self):
            minimum = setting.metadata.get("minimum")
            if minimum is not None and getattr(self, setting.name) < minimum:
                raise ValueError(f"{_camel_case(setting.name)} must be at least {minimum}")


def live_settings_from_env(environ: Mapping[str, str] = os.environ) -> LiveSettings:
    """The defaults, with the value of each field's env variable that is set."""
    types = get_type_hints(LiveSettings)
    values: dict[str, Any] = {
        name: types[name](environ[variable])
        for name, variable in _env_variables().items()
        if variable in environ
    }
    return LiveSettings(**values)


def live_settings_environment(settings: LiveSettings) -> dict[str, str]:
    """The settings as the env variables that give their defaults, which live_settings_from_env
    reads back as the same settings."""
    return {
        variable: _env_text(getattr(settings, name)) for name, variable in _env_variables().items()
    }


def _env_text(value: object) -> str:
    return str(value.value if isinstance(value, Enum) else value)


def _env_variables() -> dict[str, str]:
    """Each field that an env variable can set, and the variable."""
    return {
        setting.name: setting.metadata["env"]
        for setting in fields(LiveSettings)
        if "env" in setting.metadata
    }


def parse_live_settings(document: str, defaults: LiveSettings) -> LiveSettings:
    """The parameter's settings over the defaults. Raises ValueError or TypeError unless the
    document is a JSON object of known keys with allowed values."""
    try:
        values = json.loads(document)
    except ValueError as error:
        raise ValueError(f"is not JSON: {error}") from error
    if not isinstance(values, dict):
        raise TypeError("is not a JSON object")
    types = get_type_hints(LiveSettings)
    names = {_camel_case(setting.name): setting.name for setting in fields(LiveSettings)}
    changes: dict[str, Any] = {}
    for key, value in values.items():
        name = names.get(key)
        if name is None:
            raise ValueError(f"has an unknown key {key}")
        changes[name] = _check(key, value, types[name])
    return replace(defaults, **changes)


class LiveSettingsParameter:
    """Tug's live settings, read again once older than LIVE_SETTINGS_MAX_AGE_SECONDS. Without a
    client and a parameter name, or while the parameter does not exist, they are the defaults."""

    def __init__(
        self,
        client: Any = None,
        name: str | None = None,
        *,
        defaults: LiveSettings | None = None,
        logger: Logger | None = None,
    ) -> None:
        self._client = client
        self._name = name
        self._defaults = defaults or LiveSettings()
        self._settings = self._defaults
        self._logger = logger or getLogger(__name__)
        self._read_at: float | None = None
        self._lock = Lock()

    def current(self) -> LiveSettings:
        if self._client is None or not self._name:
            return self._defaults
        with self._lock:
            if (
                self._read_at is None
                or monotonic() - self._read_at >= LIVE_SETTINGS_MAX_AGE_SECONDS
            ):
                self._settings = self._read(self._client, self._name)
                self._read_at = monotonic()
            return self._settings

    def _read(self, client: Any, name: str) -> LiveSettings:
        """Keeps the last settings, with a warning, when the parameter can not be read or holds
        something else, so that answers never fail on it."""
        try:
            document = client.get_parameter(Name=name)["Parameter"]["Value"]
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code")
            if code == "ParameterNotFound":
                return self._defaults
            self._logger.warning("Kept the live settings: could not read %s (code=%s)", name, code)
            return self._settings
        except BotoCoreError as error:
            self._logger.warning(
                "Kept the live settings: could not read %s (%s)", name, type(error).__name__
            )
            return self._settings
        try:
            return parse_live_settings(document, self._defaults)
        except (TypeError, ValueError) as error:
            self._logger.warning("Kept the live settings: %s %s", name, error)
            return self._settings


def _check(key: str, value: Any, field_type: Any) -> Any:
    """The parameter's value as its field's type. Raises TypeError or ValueError for a value
    that the field does not allow."""
    if field_type is int:
        # JSON's true and false would pass as Python's 1 and 0.
        if type(value) is not int:
            raise TypeError(f"{key} must be a whole number")
        return value
    if isinstance(field_type, type) and issubclass(field_type, Enum):
        allowed = [member.value for member in field_type]
        if type(value) is not str or value not in allowed:
            raise ValueError(f"{key} must be one of {', '.join(allowed)}")
        return field_type(value)
    raise NotImplementedError(f"Live settings can not check {field_type} values yet")


def _camel_case(name: str) -> str:
    first, *rest = name.split("_")
    return first + "".join(word.title() for word in rest)
