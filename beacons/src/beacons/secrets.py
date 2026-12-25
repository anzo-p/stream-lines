"""AWS Parameter Store integration."""

from __future__ import annotations

from boto3.session import Session

ALPHAVANTAGE_API_KEY_PARAMETER = "/prod/alpha-vantage/api-key"


def get_alphavantage_api_key(session: Session) -> str:
    """Fetch the Alpha Vantage API key from AWS Parameter Store."""

    client = session.client("ssm")
    response = client.get_parameter(Name=ALPHAVANTAGE_API_KEY_PARAMETER, WithDecryption=True)
    return response["Parameter"]["Value"].strip()
