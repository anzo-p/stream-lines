import json
from contextlib import closing
from logging import Logger
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from ..invocation import Invocation

MAX_CODE_CHARS = 8_000
MAX_OUTPUT_CHARS = 2_500
# Generous on purpose: real analysis code can take a while, and giving up early just to
# return a vague "unavailable" is worse than waiting. Clamped below to whatever is actually
# left of the request deadline. The client's read_timeout (set in app.py) is kept above this
# so the socket is never the thing that cuts a run short.
SESSION_TIMEOUT_SECONDS = 90
# Only an empty cell is null. By default pandas also drops text such as "NA", which is a ticker.
LOAD_RESULTS = """import pandas as _tug_pandas
athena_results = {{
    query_id: _tug_pandas.read_csv(file, keep_default_na=False, na_values=["", "NaN"])
    for query_id, file in {files}.items()
}}"""


class CodeInterpreter:
    def __init__(self, client: Any, identifier: str, logger: Logger) -> None:
        self.client = client
        self.identifier = identifier
        self.logger = logger

    def run(
        self,
        code: object,
        results: dict[str, str],
        invocation: Invocation,
    ) -> dict[str, Any]:
        """Runs the code with the CSV results as DataFrames in athena_results, by query ID."""
        if not isinstance(code, str) or not code.strip() or len(code) > MAX_CODE_CHARS:
            return {"error": f"Provide Python code of at most {MAX_CODE_CHARS} characters."}
        files = {query_id: f"{query_id}.csv" for query_id in results}
        source = f"{LOAD_RESULTS.format(files=json.dumps(files))}\n{code}"
        session = None
        try:
            invocation.require_to_go_on()
            # Never ask AWS to keep a sandbox alive longer than this request can wait for it.
            seconds_left = int(invocation.seconds_left())
            session_timeout = max(1, min(SESSION_TIMEOUT_SECONDS, seconds_left))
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
            invocation.require_to_go_on()
            content = [{"path": files[query_id], "text": csv} for query_id, csv in results.items()]
            written = self._invoke(session, "writeFiles", {"content": content}, invocation)
            if written is None or written.get("isError"):
                self.logger.warning(
                    "Python sandbox refused the query results (request_id=%s).",
                    invocation.request_id,
                )
                return {"error": "The query results could not be copied to the Python sandbox."}
            result = self._invoke(
                session, "executeCode", {"language": "python", "code": source}, invocation
            )
            if result is not None:
                return _code_result(result)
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

    def _invoke(
        self, session: str, name: str, arguments: dict[str, Any], invocation: Invocation
    ) -> dict[str, Any] | None:
        response = self.client.invoke_code_interpreter(
            codeInterpreterIdentifier=self.identifier,
            sessionId=session,
            name=name,
            arguments=arguments,
        )
        with closing(response["stream"]) as stream:
            for event in stream:
                invocation.require_to_go_on()
                if "result" in event:
                    result: dict[str, Any] = event["result"]
                    return result
        return None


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
    if reply["truncated"]:
        reply["truncation_note"] = (
            f"The code printed {len(output):,} characters, and only the first "
            f"{MAX_OUTPUT_CHARS:,} are shown. Print only the totals, rankings or few rows that "
            "the answer needs."
        )
    if result.get("isError") or structured.get("exitCode", 0) != 0:
        reply["error"] = "Python execution failed."
    return reply
