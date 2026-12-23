"""Settings that can change while Tug runs: an SSM parameter of JSON, read again once a minute.

An env setting can move in here: its variable then gives the field's default, and the parameter
overrides it.
"""

import json
from dataclasses import dataclass, fields, replace
from logging import Logger, getLogger
from threading import Lock
from time import monotonic
from typing import Any, Literal, get_args, get_origin, get_type_hints

from botocore.exceptions import BotoCoreError, ClientError

from ..model_context.catalog import DescriptionStyle

LIVE_SETTINGS_MAX_AGE_SECONDS = 60


@dataclass(frozen=True)
class LiveSettings:
    """Each field is a key of the parameter's JSON, in camelCase, such as dataDescriptions."""

    data_descriptions: DescriptionStyle = "human"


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
    names = {_camel_case(field.name): field.name for field in fields(LiveSettings)}
    changes: dict[str, Any] = {}
    for key, value in values.items():
        name = names.get(key)
        if name is None:
            raise ValueError(f"has an unknown key {key}")
        allowed = _allowed(types[name])
        if value not in allowed:
            raise ValueError(f"{key} must be one of {', '.join(map(json.dumps, allowed))}")
        changes[name] = value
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


def _allowed(field_type: Any) -> tuple[Any, ...]:
    if get_origin(field_type) is not Literal:
        raise NotImplementedError(f"Live settings can not check {field_type} values yet")
    return get_args(field_type)


def _camel_case(name: str) -> str:
    first, *rest = name.split("_")
    return first + "".join(word.title() for word in rest)
