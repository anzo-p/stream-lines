import json
import re
from time import monotonic, sleep

from botocore.exceptions import BotoCoreError, ClientError
from sqlglot import exp, parse
from sqlglot.errors import ErrorLevel, SqlglotError
from sqlglot.optimizer.scope import traverse_scope

from .deadline import require_time_remaining
from .partitions import enforce_partition_filters


CATALOG = "AwsDataCatalog"
MAX_ROWS = 100
MAX_RESULT_BYTES = 24_000
QUERY_TIMEOUT = 30
TERMINAL_QUERY_STATES = {"SUCCEEDED", "FAILED", "CANCELLED"}


def read_only_sql(sql, database, table, *, partitions=None):
    if not isinstance(sql, str) or len(sql) > 12_000:
        raise ValueError("The tool expects one SQL query of at most 12,000 characters.")
    try:
        statements = parse(sql, read="trino")
        if len(statements) != 1 or not isinstance(statements[0], exp.Query):
            raise ValueError("Use one SELECT query.")
        query = statements[0]
        if query.find(exp.Into, exp.Lock, exp.Command):
            raise ValueError("Use a read-only SELECT query.")

        found_table = False
        scans_by_scope = []
        for scope in traverse_scope(query):
            scans = {}
            for alias, (_, source) in scope.selected_sources.items():
                if not isinstance(source, exp.Table):
                    continue
                if (
                    not isinstance(source.this, exp.Identifier)
                    or source.name.lower() != table
                    or source.db.lower() not in ("", database)
                    or source.catalog.lower() not in ("", CATALOG.lower())
                ):
                    raise ValueError(f"Only {database}.{table} can be queried.")
                scans[alias.lower()] = source
                found_table = True
            scans_by_scope.append((scope, scans))

        if not found_table:
            raise ValueError(f"Query {database}.{table} to access market data.")

        if partitions is not None:
            enforce_partition_filters(scans_by_scope, partitions)

        limit = query.args.get("limit")
        if limit is None:
            query = query.limit(MAX_ROWS)
        elif (
            not isinstance(limit, exp.Limit)
            or not isinstance(limit.expression, exp.Literal)
            or not limit.expression.is_int
            or int(limit.expression.this) < 1
        ):
            raise ValueError("Use LIMIT with a positive integer.")
        elif int(limit.expression.this) > MAX_ROWS:
            limit.set("expression", exp.Literal.number(MAX_ROWS))
        return query.sql(dialect="trino", comments=False, unsupported_level=ErrorLevel.RAISE)
    except SqlglotError as error:
        raise ValueError("Use valid Athena engine 3 SQL.") from error


class AthenaBars:
    def __init__(self, client, *, database, table, workgroup, logger):
        self.client = client
        self.database = database
        self.table = table
        self.workgroup = workgroup
        self.logger = logger

    def latest_regular_bar_vwap(self, ticker, latest_partition, deadline, invocation):
        if not isinstance(ticker, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,14}", ticker):
            raise ValueError("Provide one ticker symbol, such as NVDA.")
        ticker = ticker.upper()
        base = (
            "SELECT market_timestamp, MIN(volume_weighted_avg_price) AS vwap, "
            "MAX(volume_weighted_avg_price) AS max_vwap "
            f"FROM {self.database}.{self.table} "
            f"WHERE ticker = '{ticker}' AND regular_trading_hours = true"
        )
        newest = " GROUP BY market_timestamp ORDER BY market_timestamp DESC LIMIT 1"
        if latest_partition is not None:
            result = self.query_bars(
                f"{base} AND partition_start = '{latest_partition.isoformat()}'{newest}",
                deadline,
                invocation,
            )
            if result.get("rows") or "error" in result:
                return ticker, result
        return ticker, self.query_bars(base + newest, deadline, invocation)

    def query_bars(self, sql, deadline, invocation, *, partitions=None):
        validated_sql = read_only_sql(sql, self.database, self.table, partitions=partitions)
        require_time_remaining(deadline)
        invocation.submit_sql(validated_sql)
        execution_id = self.client.start_query_execution(
            QueryString=validated_sql,
            QueryExecutionContext={"Catalog": CATALOG, "Database": self.database},
            WorkGroup=self.workgroup,
        )["QueryExecutionId"]
        invocation.record_query(execution_id)
        poll_deadline = min(deadline, monotonic() + QUERY_TIMEOUT)
        status = {}
        execution = {}
        try:
            while monotonic() < poll_deadline:
                execution = self.client.get_query_execution(QueryExecutionId=execution_id)["QueryExecution"]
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
            invocation.record_query(execution_id, execution.get("Statistics", {}).get("DataScannedInBytes"))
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
            summary = "Athena cancelled the query." if state == "CANCELLED" else "The Athena query failed."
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

        results = self.client.get_query_results(QueryExecutionId=execution_id, MaxResults=MAX_ROWS + 1)
        require_time_remaining(deadline)
        result_set = results["ResultSet"]
        columns = [column["Name"] for column in result_set["ResultSetMetadata"]["ColumnInfo"]]
        rows = []
        bytes_left = MAX_RESULT_BYTES - len(json.dumps(columns))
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
