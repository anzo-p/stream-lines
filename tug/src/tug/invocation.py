import logging
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import astuple, dataclass
from threading import Event, Lock
from time import monotonic
from typing import Any
from uuid import uuid4

from .conversation import patience_seconds

REQUEST_TIMEOUT = patience_seconds("tug")
QUESTION_HELPER_TIMEOUT = patience_seconds("questionHelper")


class RequestDeadlineExceeded(Exception):
    pass


class RequestStopped(Exception):
    """The request ended before its answer, so the work on it stops too."""


@dataclass(frozen=True)
class TokenUsage:
    """The tokens that model calls were billed for."""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0

    @property
    def total(self) -> int:
        return sum(astuple(self))

    def __add__(self, other: "TokenUsage") -> "TokenUsage":
        return TokenUsage(*(mine + theirs for mine, theirs in zip(astuple(self), astuple(other))))


def invocation_logger() -> logging.Logger:
    logger = logging.getLogger("tug.invocations")
    if not logger.handlers:
        logger.addHandler(logging.StreamHandler(sys.stdout))
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger


class Invocation:
    def __init__(self) -> None:
        self.request_id = uuid4().hex
        self.started_at = monotonic()
        # A draft gets less time, which api.py sets.
        self.deadline = self.started_at + REQUEST_TIMEOUT
        self.outcome: str | None = None
        self.model_id: str | None = None
        self.earlier_turns = 0
        self.preferences_used = 0
        self.kept_in_memory = False
        self.report_progress: Callable[[str], None] = lambda update: None
        self._lock = Lock()
        self._service_seconds = {
            "memory": 0.0,
            "guardrail": 0.0,
            "glue": 0.0,
            "bedrock": 0.0,
            "athena": 0.0,
            "code_interpreter": 0.0,
        }
        self._active_call: tuple[str, float] | None = None
        self._guardrail: dict[str, str | float | None] = {}
        self._bedrock_calls = 0
        self._token_usage = TokenUsage()
        self._sql_query_attempts = 0
        self._stop_reason: str | None = None
        self._submitted_sql: set[str] = set()
        self._queries: dict[str, int | None] = {}
        self._limits_reached: list[str] = []
        self._answer_markup: str | None = None
        self._stopped = Event()

    def stop(self) -> None:
        """Tells the work on this request to stop, because the request has ended."""
        self._stopped.set()

    @property
    def stopped(self) -> bool:
        return self._stopped.is_set()

    def pause(self, seconds: float) -> None:
        """Waits the seconds, or raises RequestStopped as soon as the request stops."""
        if self._stopped.wait(seconds):
            raise RequestStopped

    def seconds_left(self) -> float:
        return self.deadline - monotonic()

    def require_to_go_on(self) -> None:
        """Raises when the request has stopped or its time has run out."""
        if self.stopped:
            raise RequestStopped
        if self.seconds_left() <= 0:
            raise RequestDeadlineExceeded

    @contextmanager
    def measure(self, service: str) -> Iterator[None]:
        started = monotonic()
        with self._lock:
            self._active_call = service, started
            if service == "bedrock":
                self._bedrock_calls += 1
        try:
            yield
        finally:
            with self._lock:
                self._service_seconds[service] += monotonic() - started
                self._active_call = None

    @property
    def bedrock_calls(self) -> int:
        with self._lock:
            return self._bedrock_calls

    @property
    def token_usage(self) -> TokenUsage:
        with self._lock:
            return self._token_usage

    def record_token_usage(self, usage: TokenUsage) -> None:
        with self._lock:
            self._token_usage += usage

    def record_stop_reason(self, reason: str) -> None:
        with self._lock:
            self._stop_reason = reason

    def record_guardrail(
        self,
        category: str,
        *,
        decision: str,
        score: float | None = None,
        error_code: str | None = None,
    ) -> None:
        with self._lock:
            self._guardrail = {
                "guardrail_category": category,
                "guardrail_decision": decision,
                "guardrail_score": score,
                "guardrail_error_code": error_code,
            }

    def submit_sql(self, sql: str) -> None:
        with self._lock:
            if sql in self._submitted_sql:
                raise ValueError(
                    "Tug already submitted this SQL. Change the query before retrying."
                )
            self._submitted_sql.add(sql)

    def record_sql_query_attempt(self) -> int:
        with self._lock:
            self._sql_query_attempts += 1
            return self._sql_query_attempts

    def record_limit_reached(self, limit: str) -> None:
        with self._lock:
            self._limits_reached.append(limit)

    def record_answer_markup(self, handling: str) -> None:
        with self._lock:
            self._answer_markup = handling

    def record_query(self, query_id: str, bytes_scanned: int | None = None) -> None:
        with self._lock:
            self._queries[query_id] = bytes_scanned

    def summary(self, status_code: int) -> dict[str, Any]:
        with self._lock:
            now = monotonic()
            seconds = self._service_seconds.copy()
            active_service = None
            if self._active_call is not None:
                active_service, started = self._active_call
                seconds[active_service] += now - started
            scan_sizes = list(self._queries.values())
            bytes_scanned = (
                sum(size for size in scan_sizes if size is not None)
                if None not in scan_sizes
                else None
            )
            return {
                "event": "invocation_completed",
                "request_id": self.request_id,
                "outcome": self.outcome
                or ("internal_error" if status_code >= 500 else "invalid_request"),
                "http_status": status_code,
                "model_id": self.model_id,
                "earlier_turns": self.earlier_turns,
                "preferences_used": self.preferences_used,
                "kept_in_memory": self.kept_in_memory,
                "elapsed_ms": round(1000 * (now - self.started_at)),
                "memory_ms": round(1000 * seconds["memory"]),
                "guardrail_ms": round(1000 * seconds["guardrail"]),
                **self._guardrail,
                "glue_ms": round(1000 * seconds["glue"]),
                "bedrock_ms": round(1000 * seconds["bedrock"]),
                "athena_ms": round(1000 * seconds["athena"]),
                "code_interpreter_ms": round(1000 * seconds["code_interpreter"]),
                "active_service": active_service,
                "bedrock_calls": self._bedrock_calls,
                "bedrock_input_tokens": self._token_usage.input,
                "bedrock_output_tokens": self._token_usage.output,
                "bedrock_cache_read_tokens": self._token_usage.cache_read,
                "bedrock_cache_write_tokens": self._token_usage.cache_write,
                "bedrock_stop_reason": self._stop_reason,
                "sql_query_attempts": self._sql_query_attempts,
                "limits_reached": list(self._limits_reached),
                "answer_markup": self._answer_markup,
                "query_ids": list(self._queries),
                "athena_bytes_scanned": bytes_scanned,
            }
