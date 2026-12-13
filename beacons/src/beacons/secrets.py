"""AWS Secrets Manager integration."""

from __future__ import annotations

import json

import boto3

ALPHAVANTAGE_SECRET = "prod/alphaVantage/api"
ALPHAVANTAGE_API_KEY_FIELD = "alpha-vantage.authentication.api-key"


class SecretError(RuntimeError):
    """Raised when a secret cannot be resolved into an API key."""


def get_alphavantage_api_key(region: str) -> str:
    """Fetch the Alpha Vantage API key from AWS Secrets Manager."""

    client = boto3.session.Session(region_name=region).client("secretsmanager")
    return parse_api_key(client.get_secret_value(SecretId=ALPHAVANTAGE_SECRET)["SecretString"])


def parse_api_key(secret: str) -> str:
    """Extract the API key from the JSON of the secret. Errors never contain the secret."""

    try:
        fields = json.loads(secret)
    except json.JSONDecodeError:
        raise SecretError(f"{ALPHAVANTAGE_SECRET} is not JSON.") from None

    api_key = fields.get(ALPHAVANTAGE_API_KEY_FIELD) if isinstance(fields, dict) else None
    if not isinstance(api_key, str) or not api_key.strip():
        raise SecretError(f"{ALPHAVANTAGE_SECRET} has no text in {ALPHAVANTAGE_API_KEY_FIELD}.")
    return api_key.strip()
