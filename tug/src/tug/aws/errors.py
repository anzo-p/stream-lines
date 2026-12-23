"""What an AWS failure says, as Tug logs it."""

from botocore.exceptions import BotoCoreError, ClientError

_LONGEST_MESSAGE = 300


def aws_error_code(error: BotoCoreError | ClientError) -> str:
    if isinstance(error, ClientError):
        return str(error.response.get("Error", {}).get("Code", type(error).__name__))
    return type(error).__name__


def aws_error_details(error: BotoCoreError | ClientError) -> str:
    """The code, then AWS's own message, which tells apart limits that share a code, such as
    tokens and requests per minute."""
    if isinstance(error, ClientError):
        message = error.response.get("Error", {}).get("Message")
    else:
        message = str(error)
    code = aws_error_code(error)
    return f"{code}: {message[:_LONGEST_MESSAGE]}" if message else code
