"""AWS Secrets Manager integration."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from typing import Any

import boto3


class SecretError(RuntimeError):
    """Raised when a secret cannot be resolved into an API key."""


def get_alphavantage_api_key(secret_id: str, region: str) -> str:
    """Fetch the Alpha Vantage API key from AWS Secrets Manager."""

    session = boto3.session.Session(region_name=region)
    client = session.client("secretsmanager")
    response = client.get_secret_value(SecretId=secret_id)
    return parse_api_key_secret(response)


def parse_api_key_secret(secret_response: Mapping[str, Any]) -> str:
    """Extract an API key from a Secrets Manager response."""

    if "SecretString" in secret_response:
        secret_value = secret_response["SecretString"]
    elif "SecretBinary" in secret_response:
        binary_secret = secret_response["SecretBinary"]
        if not isinstance(binary_secret, bytes):
            raise SecretError("SecretBinary must be bytes.")
        secret_value = base64.b64decode(binary_secret).decode("utf-8")
    else:
        raise SecretError("Secret response did not contain SecretString or SecretBinary.")

    if not isinstance(secret_value, str) or not secret_value.strip():
        raise SecretError("Secret value is empty.")

    stripped_secret = secret_value.strip()
    try:
        parsed_secret = json.loads(stripped_secret)
    except json.JSONDecodeError:
        return stripped_secret

    if isinstance(parsed_secret, dict):
        api_key = parsed_secret.get("api_key") or parsed_secret.get("ALPHAVANTAGE_API_KEY")
        if isinstance(api_key, str) and api_key.strip():
            return api_key.strip()

    raise SecretError("JSON secret must contain api_key or ALPHAVANTAGE_API_KEY.")
