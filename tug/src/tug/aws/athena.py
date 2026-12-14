import json
import re
from logging import Logger
from time import monotonic, sleep
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from ..deadline import require_time_remaining
from ..invocation import Invocation

QUERY_TIMEOUT = 30
MALFORMED_QUERY = "MALFORMED_QUERY"
TERMINAL_QUERY_STATES = {"SUCCEEDED", "FAILED", "CANCELLED"}


class MalformedQuery(ValueError):
    """Athena refused to start the query because it cannot parse the SQL."""


class Athena:
    def __init__(self, client: Any, *, workgroup: str, logger: Logger) -> None:
        self.client = client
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
        max_rows: int,
        max_result_bytes: int,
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

        results = self.client.get_query_results(
            QueryExecutionId=execution_id, MaxResults=max_rows + 1
        )
        require_time_remaining(deadline)
        result_set = results["ResultSet"]
        columns = [column["Name"] for column in result_set["ResultSetMetadata"]["ColumnInfo"]]
        rows = []
        bytes_left = max_result_bytes - len(json.dumps(columns))
        truncated = "NextToken" in results
        for row in result_set["Rows"][1:]:  # Athena's first row contains the column headings.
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
