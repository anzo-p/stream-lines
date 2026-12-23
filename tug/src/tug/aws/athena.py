import json
import re
from contextlib import closing
from logging import Logger
from time import monotonic, sleep
from typing import Any
from urllib.parse import urlparse

from botocore.exceptions import BotoCoreError, ClientError

from ..deadline import RequestStopped, require_time_remaining
from ..invocation import Invocation

QUERY_TIMEOUT = 30
MAX_RESULT_BYTES = 30_000_000
MALFORMED_QUERY = "MALFORMED_QUERY"
TERMINAL_QUERY_STATES = {"SUCCEEDED", "FAILED", "CANCELLED"}


class MalformedQuery(ValueError):
    """Athena refused to start the query because it cannot parse the SQL."""


class ResultTooLarge(Exception):
    """The full result is more than Python can get."""


class Athena:
    def __init__(self, client: Any, *, s3: Any, workgroup: str, logger: Logger) -> None:
        self.client = client
        self.s3 = s3
        self.workgroup = workgroup
        self.logger = logger

    def execute(
        self,
        sql: str,
        deadline: float,
        invocation: Invocation,
        *,
        database: str,
        catalog: str,
        max_shown_rows: int,
        max_shown_bytes: int,
    ) -> dict[str, Any]:
        require_time_remaining(deadline)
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
        poll_deadline = min(deadline, monotonic() + QUERY_TIMEOUT)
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
                return {
                    "error": "Athena query timed out.",
                    "failure_summary": "The Athena query timed out.",
                    "failure_code": "QUERY_TIMEOUT",
                    "query_id": execution_id,
                }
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

        require_time_remaining(deadline)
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
            return {
                "error": reason[:1000],
                "failure_summary": summary,
                "failure_code": code if re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", code) else state,
                "query_id": execution_id,
            }

        # Two more than are shown: the column headings, and a row that tells whether there are more.
        results = self.client.get_query_results(
            QueryExecutionId=execution_id, MaxResults=max_shown_rows + 2
        )
        require_time_remaining(deadline)
        result_set = results["ResultSet"]
        columns = [column["Name"] for column in result_set["ResultSetMetadata"]["ColumnInfo"]]
        rows = []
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
            return {
                "error": "Athena results could not fit in the tool response. Try a narrower query.",
                "failure_summary": "The Athena result was too large to use.",
                "failure_code": "RESULT_TOO_LARGE",
                "query_id": execution_id,
            }
        return {"columns": columns, "rows": rows, "truncated": truncated, "query_id": execution_id}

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
