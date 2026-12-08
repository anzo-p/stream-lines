import json
from contextlib import closing
from logging import Logger
from time import monotonic
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from ..deadline import require_time_remaining
from ..invocation import Invocation

MAX_CODE_CHARS = 8_000
MAX_OUTPUT_CHARS = 6_000
# Generous on purpose: real analysis code can take a while, and giving up early just to
# return a vague "unavailable" is worse than waiting. Clamped below to whatever is actually
# left of the request deadline. The client's read_timeout (set in app.py) is kept above this
# so the socket is never the thing that cuts a run short.
SESSION_TIMEOUT_SECONDS = 90


class CodeInterpreter:
    def __init__(self, client: Any, identifier: str, logger: Logger) -> None:
        self.client = client
        self.identifier = identifier
        self.logger = logger

    def run(
        self,
        code: object,
        results: dict[str, dict[str, Any]],
        deadline: float,
        invocation: Invocation,
    ) -> dict[str, Any]:
        if not isinstance(code, str) or not code.strip() or len(code) > MAX_CODE_CHARS:
            return {"error": f"Provide Python code of at most {MAX_CODE_CHARS} characters."}
        # Embed Athena rows as data, including when a string value contains Python syntax.
        source = f"import json as _tug_json\nathena_results = _tug_json.loads({json.dumps(results)!r})\n{code}"
        session = None
        try:
            require_time_remaining(deadline)
            # Never ask AWS to keep a sandbox alive longer than this request can wait for it.
            session_timeout = max(1, min(SESSION_TIMEOUT_SECONDS, int(deadline - monotonic())))
            if session_timeout < SESSION_TIMEOUT_SECONDS:
                self.logger.warning(
                    "Python sandbox given %ss instead of the usual %ss; the request deadline "
                    "is close (request_id=%s).",
                    session_timeout,
                    SESSION_TIMEOUT_SECONDS,
                    invocation.request_id,
                )
            session = self.client.start_code_interpreter_session(
                codeInterpreterIdentifier=self.identifier,
                sessionTimeoutSeconds=session_timeout,
            )["sessionId"]
            require_time_remaining(deadline)
            response = self.client.invoke_code_interpreter(
                codeInterpreterIdentifier=self.identifier,
                sessionId=session,
                name="executeCode",
                arguments={"language": "python", "code": source},
            )
            with closing(response["stream"]) as stream:
                for event in stream:
                    require_time_remaining(deadline)
                    if "result" in event:
                        return _code_result(event["result"])
            self.logger.warning(
                "Python sandbox closed its stream with no result after a %ss budget "
                "(request_id=%s).",
                session_timeout,
                invocation.request_id,
            )
            return {"error": "The Python sandbox returned no execution result."}
        except (BotoCoreError, ClientError) as error:
            self.logger.warning(
                "Python sandbox call failed after a %ss budget (request_id=%s, error_type=%s)",
                session_timeout,
                invocation.request_id,
                type(error).__name__,
            )
            return {"error": "The Python sandbox is temporarily unavailable."}
        finally:
            if session is not None:
                try:
                    self.client.stop_code_interpreter_session(
                        codeInterpreterIdentifier=self.identifier,
                        sessionId=session,
                    )
                except (BotoCoreError, ClientError) as error:
                    self.logger.warning(
                        "Could not stop Python sandbox session (request_id=%s, error_type=%s)",
                        invocation.request_id,
                        type(error).__name__,
                    )


def _code_result(result: dict[str, Any]) -> dict[str, Any]:
    structured = result.get("structuredContent", {})
    output = "\n".join(
        entry["text"] for entry in result.get("content", []) if entry["type"] == "text"
    )
    if not output:
        output = "\n".join(filter(None, (structured.get("stdout"), structured.get("stderr"))))
    reply: dict[str, Any] = {
        "output": output[:MAX_OUTPUT_CHARS],
        "truncated": len(output) > MAX_OUTPUT_CHARS,
    }
    if result.get("isError") or structured.get("exitCode", 0) != 0:
        reply["error"] = "Python execution failed."
    return reply
