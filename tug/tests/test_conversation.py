import unittest

from tug.conversation import patience_seconds
from tug.invocation import REQUEST_TIMEOUT


class PatienceTests(unittest.TestCase):
    def test_each_part_outlasts_the_part_it_waits_for(self) -> None:
        self.assertEqual(REQUEST_TIMEOUT, patience_seconds("tug"))
        self.assertGreater(patience_seconds("tugWorker"), patience_seconds("tug"))
        self.assertGreater(patience_seconds("brook"), patience_seconds("tug"))
        self.assertGreater(patience_seconds("brookLambda"), patience_seconds("brook"))

    def test_adds_up_the_margins_after_a_part(self) -> None:
        patience = {
            "first": {"seconds": 100},
            "second": {"after": "first", "plusSeconds": 10},
            "third": {"after": "second", "plusSeconds": 5},
        }

        self.assertEqual(patience_seconds("third", patience), 115)

    def test_rejects_a_part_that_does_not_outlast_its_wait_or_waits_for_itself(self) -> None:
        for patience, problem in (
            ({"a": {"seconds": 1}, "b": {"after": "a", "plusSeconds": 0}}, "must outlast a"),
            (
                {"a": {"after": "b", "plusSeconds": 1}, "b": {"after": "a", "plusSeconds": 1}},
                "itself",
            ),
        ):
            with self.subTest(problem=problem), self.assertRaisesRegex(ValueError, problem):
                patience_seconds("b", patience)


if __name__ == "__main__":
    unittest.main()
