import io
import logging
import unittest
from typing import Any
from unittest.mock import Mock

from fixtures import bars_catalog

from tug.aws.athena import Athena, QueryRows, ResultTooLarge
from tug.invocation import Invocation
from tug.model_context.sql.guard import MAX_RESULT_ROWS, read_only_sql


class FullResultTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = Mock()
        self.s3 = Mock()
        self.athena = Athena(
            self.client, s3=self.s3, workgroup="test", logger=logging.getLogger("test")
        )

    def shown(self, row_count: int) -> QueryRows:
        self.client.start_query_execution.return_value = {"QueryExecutionId": "query-1"}
        self.client.get_query_execution.return_value = {
            "QueryExecution": {"Status": {"State": "SUCCEEDED"}}
        }
        rows = ["count", *map(str, range(row_count))]

        def results(*, QueryExecutionId: str, MaxResults: int) -> dict[str, Any]:
            return {
                "ResultSet": {
                    "ResultSetMetadata": {"ColumnInfo": [{"Name": "count"}]},
                    "Rows": [{"Data": [{"VarCharValue": row}]} for row in rows[:MaxResults]],
                },
                "NextToken": "Athena also sends this when no rows are left",
            }

        self.client.get_query_results.side_effect = results
        result = self.athena.execute(
            f"SELECT {row_count}",
            Invocation(),
            database="markets",
            catalog="AwsDataCatalog",
            max_shown_rows=3,
            max_shown_bytes=1000,
        )
        assert isinstance(result, QueryRows)
        return result

    def store(self, csv: str, *, size: int | None = None) -> None:
        self.client.get_query_execution.return_value = {
            "QueryExecution": {
                "ResultConfiguration": {"OutputLocation": "s3://bucket/results/query-1.csv"}
            }
        }
        body = csv.encode()
        self.s3.get_object.return_value = {
            "Body": io.BytesIO(body),
            "ContentLength": len(body) if size is None else size,
        }

    def test_says_when_the_result_has_more_rows_than_shown(self) -> None:
        for row_count, truncated in ((3, False), (4, True), (9, True)):
            with self.subTest(row_count=row_count):
                result = self.shown(row_count)
                self.assertEqual(len(result.rows), 3)
                self.assertEqual(result.truncated, truncated)

    def test_reads_every_row_from_the_file_athena_wrote(self) -> None:
        csv = '"ticker"\n"A"\n"NA"\n'
        self.store(csv)
        self.assertEqual(self.athena.full_result("query-1", max_rows=3), csv)
        self.s3.get_object.assert_called_once_with(Bucket="bucket", Key="results/query-1.csv")

    def test_refuses_a_result_that_is_too_big_or_may_lack_rows(self) -> None:
        self.store('"n"\n"1"\n"2"\n')
        with self.assertRaises(ResultTooLarge):
            self.athena.full_result("query-1", max_rows=2)
        self.store('"n"\n"1"\n', size=31_000_000)
        with self.assertRaises(ResultTooLarge):
            self.athena.full_result("query-1", max_rows=2)

    def test_sql_keeps_a_larger_limit_for_python(self) -> None:
        sql = "SELECT ticker FROM markets.bars"
        self.assertIn(f"LIMIT {MAX_RESULT_ROWS}", read_only_sql(sql, bars_catalog()))
        self.assertIn("LIMIT 5000", read_only_sql(f"{sql} LIMIT 5000", bars_catalog()))
        self.assertIn(
            f"LIMIT {MAX_RESULT_ROWS}", read_only_sql(f"{sql} LIMIT 9000000", bars_catalog())
        )

    def test_sql_refuses_a_decimal_that_rounds_to_whole_numbers(self) -> None:
        for decimal in ("CAST(closing_price AS DECIMAL)", "CAST(closing_price AS DECIMAL(10))"):
            with self.subTest(decimal), self.assertRaisesRegex(ValueError, "Use DOUBLE"):
                read_only_sql(f"SELECT {decimal} FROM markets.bars", bars_catalog())
        sql = "SELECT CAST(closing_price AS DECIMAL(10, 2)) FROM markets.bars"
        self.assertIn("DECIMAL(10, 2)", read_only_sql(sql, bars_catalog()))


if __name__ == "__main__":
    unittest.main()
