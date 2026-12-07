import logging
import sys
from contextlib import contextmanager
from threading import Lock
from time import monotonic
from uuid import uuid4


def invocation_logger():
    logger = logging.getLogger("tug.invocations")
    if not logger.handlers:
        logger.addHandler(logging.StreamHandler(sys.stdout))
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger


class Invocation:
    def __init__(self):
        self.request_id = uuid4().hex
        self.started_at = monotonic()
        self.outcome = None
        self.model_id = None
        self._lock = Lock()
        self._service_seconds = {
            "guardrail": 0.0,
            "glue": 0.0,
            "bedrock": 0.0,
            "athena": 0.0,
            "code_interpreter": 0.0,
        }
        self._active_call = None
        self._guardrail = {}
        self._bedrock_calls = 0
        self._sql_query_attempts = 0
        self._stop_reason = None
        self._submitted_sql = set()
        self._queries = {}

    @contextmanager
    def measure(self, service):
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

    def record_stop_reason(self, reason):
        with self._lock:
            self._stop_reason = reason

    def record_guardrail(self, category, *, decision, score=None, error_code=None):
        with self._lock:
            self._guardrail = {
                "guardrail_category": category,
                "guardrail_decision": decision,
                "guardrail_score": score,
                "guardrail_error_code": error_code,
            }

    def submit_sql(self, sql):
        with self._lock:
            if sql in self._submitted_sql:
                raise ValueError(
                    "Tug already submitted this SQL. Change the query before retrying."
                )
            self._submitted_sql.add(sql)

    def record_sql_query_attempt(self):
        with self._lock:
            self._sql_query_attempts += 1
            return self._sql_query_attempts

    def record_query(self, query_id, bytes_scanned=None):
        with self._lock:
            self._queries[query_id] = bytes_scanned

    def summary(self, status_code):
        with self._lock:
            now = monotonic()
            seconds = self._service_seconds.copy()
            active_service = None
            if self._active_call is not None:
                active_service, started = self._active_call
                seconds[active_service] += now - started
            scan_sizes = list(self._queries.values())
            bytes_scanned = sum(scan_sizes) if None not in scan_sizes else None
            return {
                "event": "invocation_completed",
                "request_id": self.request_id,
                "outcome": self.outcome
                or ("internal_error" if status_code >= 500 else "invalid_request"),
                "http_status": status_code,
                "model_id": self.model_id,
                "elapsed_ms": round(1000 * (now - self.started_at)),
                "guardrail_ms": round(1000 * seconds["guardrail"]),
                **self._guardrail,
                "glue_ms": round(1000 * seconds["glue"]),
                "bedrock_ms": round(1000 * seconds["bedrock"]),
                "athena_ms": round(1000 * seconds["athena"]),
                "code_interpreter_ms": round(1000 * seconds["code_interpreter"]),
                "active_service": active_service,
                "bedrock_calls": self._bedrock_calls,
                "bedrock_stop_reason": self._stop_reason,
                "sql_query_attempts": self._sql_query_attempts,
                "query_ids": list(self._queries),
                "athena_bytes_scanned": bytes_scanned,
            }
