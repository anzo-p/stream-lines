import logging
import unittest
from time import monotonic
from unittest.mock import Mock

from tug.aws.athena import Athena
from tug.deadline import RequestStopped
from tug.invocation import Invocation


class QueryStopTests(unittest.TestCase):
    def test_a_stop_while_athena_runs_the_query_cancels_it(self) -> None:
        client = Mock()
        client.start_query_execution.return_value = {"QueryExecutionId": "query-1"}
        client.get_query_execution.return_value = {
            "QueryExecution": {"Status": {"State": "RUNNING"}}
        }
        athena = Athena(client, s3=Mock(), workgroup="test", logger=logging.getLogger("test"))
        invocation = Invocation()
        invocation.stop()

        with self.assertRaises(RequestStopped):
            athena.execute(
                "SELECT 1",
                monotonic() + 10,
                invocation,
                database="markets",
                catalog="AwsDataCatalog",
                max_shown_rows=3,
                max_shown_bytes=1000,
            )

        client.stop_query_execution.assert_called_once_with(QueryExecutionId="query-1")


if __name__ == "__main__":
    unittest.main()
