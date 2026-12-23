import json
import re
from contextlib import closing
from dataclasses import dataclass
from logging import Logger
from time import monotonic, sleep
from typing import Any, TypeAlias
from urllib.parse import urlparse

from botocore.exceptions import BotoCoreError, ClientError

from ..invocation import Invocation, RequestStopped

QUERY_TIMEOUT = 30
MAX_RESULT_BYTES = 30_000_000
MALFORMED_QUERY = "MALFORMED_QUERY"
TERMINAL_QUERY_STATES = {"SUCCEEDED", "FAILED", "CANCELLED"}


class MalformedQuery(ValueError):
    """Athena refused to start the query because it cannot parse the SQL."""


class ResultTooLarge(Exception):
    """The full result is more than Python can get."""


@dataclass(frozen=True)
class QueryRows:
    """The rows of a finished query that the model sees: at most the shown rows."""

    query_id: str
    columns: list[str]
    rows: list[list[str | None]]
    truncated: bool

    def as_tool_output(self) -> dict[str, Any]:
        return {
            "columns": self.columns,
            "rows": self.rows,
            "truncated": self.truncated,
            "query_id": self.query_id,
        }


@dataclass(frozen=True)
class QueryFailure:
    """A query with no rows to use: the error for the model, the summary for the user and the
    code for the log."""

    query_id: str
    error: str
    summary: str
    code: str

    def as_tool_output(self) -> dict[str, Any]:
        return {"error": self.error, "query_id": self.query_id}


QueryResult: TypeAlias = QueryRows | QueryFailure


class Athena:
    def __init__(self, client: Any, *, s3: Any, workgroup: str, logger: Logger) -> None:
        self.client = client
        self.s3 = s3
        self.workgroup = workgroup
        self.logger = logger

    def execute(
        self,
        sql: str,
        invocation: Invocation,
        *,
        database: str,
        catalog: str,
        max_shown_rows: int,
        max_shown_bytes: int,
    ) -> QueryResult:
        invocation.require_to_go_on()
        invocation.submit_sql(sql)
        try:
            execution_id = self.client.start_query_execution(
                QueryString=sql,
                QueryExecutionContext={"Catalog": catalog, "Database": database},
                WorkGroup=self.workgroup,
            )["QueryExecutionId"]
        except ClientError as error:
            if error.response.get("AthenaErrorCode") != MALFORMED_QUERY:
                raise
            reason = error.response.get("Error", {}).get("Message", MALFORMED_QUERY)
            raise MalformedQuery(f"Athena cannot parse the SQL: {reason[:1000]}") from error
        invocation.record_query(execution_id)
        poll_deadline = min(invocation.deadline, monotonic() + QUERY_TIMEOUT)
        status: dict[str, Any] = {}
        execution: dict[str, Any] = {}
        try:
            while monotonic() < poll_deadline:
                if invocation.stopped:
                    raise RequestStopped
                execution = self.client.get_query_execution(QueryExecutionId=execution_id)[
                    "QueryExecution"
                ]
                status = execution["Status"]
                if status["State"] in TERMINAL_QUERY_STATES:
                    break
                sleep(max(0, min(0.5, poll_deadline - monotonic())))
            else:
                return QueryFailure(
                    execution_id,
                    error="Athena query timed out.",
                    summary="The Athena query timed out.",
                    code="QUERY_TIMEOUT",
                )
        finally:
            invocation.record_query(
                execution_id, execution.get("Statistics", {}).get("DataScannedInBytes")
            )
            if status.get("State") not in TERMINAL_QUERY_STATES:
                try:
                    self.client.stop_query_execution(QueryExecutionId=execution_id)
                except (BotoCoreError, ClientError) as error:
                    self.logger.warning(
                        "Could not stop Athena query (request_id=%s, query_id=%s, error_type=%s)",
                        invocation.request_id,
                        execution_id,
                        type(error).__name__,
                    )

        invocation.require_to_go_on()
        if status["State"] != "SUCCEEDED":
            state = status["State"]
            reason = status.get("StateChangeReason", state)
            summary = (
                "Athena cancelled the query."
                if state == "CANCELLED"
                else "The Athena query failed."
            )
            code, _, _ = reason.partition(":")
            if "AmazonS3Exception" in reason and "AccessDenied" in reason:
                summary = "Athena was denied access to the data in S3."
                code = "S3_ACCESS_DENIED"
            return QueryFailure(
                execution_id,
                error=reason[:1000],
                summary=summary,
                code=code if re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", code) else state,
            )

        # Two more than are shown: the column headings, and a row that tells whether there are more.
        results = self.client.get_query_results(
            QueryExecutionId=execution_id, MaxResults=max_shown_rows + 2
        )
        invocation.require_to_go_on()
        result_set = results["ResultSet"]
        columns = [column["Name"] for column in result_set["ResultSetMetadata"]["ColumnInfo"]]
        rows: list[list[str | None]] = []
        bytes_left = max_shown_bytes - len(json.dumps(columns))
        found = result_set["Rows"][1:]  # Athena's first row contains the column headings.
        truncated = len(found) > max_shown_rows
        for row in found[:max_shown_rows]:
            values = [cell.get("VarCharValue") for cell in row["Data"]]
            bytes_left -= len(json.dumps(values)) + 2
            if bytes_left < 0:
                truncated = True
                break
            rows.append(values)
        if truncated and not rows:
            return QueryFailure(
                execution_id,
                error="Athena results could not fit in the tool response. Try a narrower query.",
                summary="The Athena result was too large to use.",
                code="RESULT_TOO_LARGE",
            )
        return QueryRows(execution_id, columns, rows, truncated)

    def full_result(self, query_id: str, *, max_rows: int) -> str:
        """Every row of a finished query, as the CSV file that Athena wrote to S3."""
        execution = self.client.get_query_execution(QueryExecutionId=query_id)["QueryExecution"]
        location = urlparse(execution["ResultConfiguration"]["OutputLocation"])
        file = self.s3.get_object(Bucket=location.netloc, Key=location.path.lstrip("/"))
        with closing(file["Body"]) as body:
            if file["ContentLength"] > MAX_RESULT_BYTES:
                raise ResultTooLarge
            csv: str = body.read().decode()
        # The headings take one line. A result that fills the SQL limit may lack rows.
        if csv.count("\n") > max_rows:
            raise ResultTooLarge
        return csv
