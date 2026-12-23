import logging
import unittest
from typing import Any
from unittest.mock import Mock, patch

from tug.aws.athena import Athena
from tug.invocation import Invocation, RequestStopped


class QueryStopTests(unittest.TestCase):
    def test_a_stop_while_athena_runs_the_query_cancels_it(self) -> None:
        invocation = Invocation()

        def stopped_while_running(**_: object) -> dict[str, Any]:
            invocation.stop()
            return {"QueryExecution": {"Status": {"State": "RUNNING"}}}

        client = Mock()
        client.start_query_execution.return_value = {"QueryExecutionId": "query-1"}
        client.get_query_execution.side_effect = stopped_while_running
        athena = Athena(client, s3=Mock(), workgroup="test", logger=logging.getLogger("test"))

        with patch("tug.aws.athena.sleep"), self.assertRaises(RequestStopped):
            athena.execute(
                "SELECT 1",
                invocation,
                database="markets",
                catalog="AwsDataCatalog",
                max_shown_rows=3,
                max_shown_bytes=1000,
            )

        client.stop_query_execution.assert_called_once_with(QueryExecutionId="query-1")


if __name__ == "__main__":
    unittest.main()
