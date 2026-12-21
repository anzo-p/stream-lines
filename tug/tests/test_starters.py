import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from starters.pool import (
    STARTERS_FILE,
    fill,
    key,
    load,
    measured_level,
    problem,
    renew,
    save,
    shelves,
)
from starters.writer import StarterWriter, parse_starters, request
from tug.aws.bedrock import BedrockModel
from tug.model_context.data_description import companies


def pool_of(**shelves_wanted: tuple[int, list[str]]) -> dict[str, Any]:
    """market_simple=(2, ["..."]) and so on; the other lists want none."""
    sections: dict[str, Any] = {}
    for section in ("market", "financials", "joined"):
        sections[section] = {"about": f"About {section}."}
        for level in ("simple", "deep"):
            wanted, starters = shelves_wanted.get(f"{section}_{level}", (0, []))
            sections[section][level] = {"wanted": wanted, "starters": list(starters)}
    return {"levels": {"simple": "Easy.", "deep": "Harder."}, "sections": sections}


class RulesTests(unittest.TestCase):
    def test_accepts_a_short_question_with_relative_times(self) -> None:
        self.assertIsNone(problem("Which companies rose the most this week?", set()))
        self.assertIsNone(problem("May I see the biggest movers of last month?", set()))

    def test_rejects_what_is_no_starter(self) -> None:
        for text, reason in (
            ("Show the biggest movers.", "not a question"),
            ("Why " + "a" * 120 + "?", "longer than"),
            ("How did Apple do in 2025?", "a fixed date"),
            ("How did Apple do in March?", "a fixed date"),
            ("which companies ROSE the most, this week?", "a repeat"),
        ):
            with self.subTest(text=text):
                taken = {key("Which companies rose the most this week?")}
                self.assertIn(reason, problem(text, taken) or "")


class PoolTests(unittest.TestCase):
    def test_the_shared_file_holds_valid_starters(self) -> None:
        pool = load(STARTERS_FILE)
        taken: set[str] = set()
        for section, level, shelf in shelves(pool):
            for text in shelf["starters"]:
                with self.subTest(section=section, level=level, text=text):
                    self.assertIsNone(problem(text, taken))
                taken.add(key(text))

    def test_rejects_a_wanted_number_that_is_not_whole(self) -> None:
        pool = pool_of()
        pool["sections"]["market"]["deep"]["wanted"] = "15"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "starters.json"
            path.write_text(json.dumps(pool))
            with self.assertRaisesRegex(ValueError, "market.deep.wanted"):
                load(path)

    def test_saves_what_it_loads(self) -> None:
        pool = pool_of(market_simple=(2, ["Which rose?"]))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "starters.json"
            save(pool, path)
            self.assertEqual(load(path), pool)

    def test_renew_drops_the_oldest_share_of_each_list(self) -> None:
        pool = pool_of(
            market_simple=(20, [f"Old {n}?" for n in range(20)]),
            financials_deep=(5, ["Only?"]),
        )

        self.assertEqual(renew(pool, 15), 4)
        self.assertEqual(pool["sections"]["market"]["simple"]["starters"][0], "Old 3?")
        self.assertEqual(pool["sections"]["financials"]["deep"]["starters"], [])


class FillTests(unittest.TestCase):
    def test_tops_each_list_up_to_its_wanted_number(self) -> None:
        pool = pool_of(market_simple=(3, ["Kept?"]), joined_deep=(1, []))
        calls = []

        def write(pool: Any, section: str, level: str, count: int) -> list[str]:
            calls.append((section, level, count))
            return [f"New {section} {level} {n}?" for n in range(count)]

        added = fill(pool, write, report=lambda _: None)

        self.assertEqual(added, 3)
        self.assertEqual(calls, [("market", "simple", 2), ("joined", "deep", 1)])
        self.assertEqual(
            pool["sections"]["market"]["simple"]["starters"],
            ["Kept?", "New market simple 0?", "New market simple 1?"],
        )

    def test_asks_again_for_what_the_rules_left_out(self) -> None:
        pool = pool_of(market_simple=(2, ["Kept?"]))
        replies = iter([["Kept?", "In 2025?", "No question"], ["Fresh?"]])

        added = fill(pool, lambda *_: next(replies), report=lambda _: None)

        self.assertEqual(added, 1)
        self.assertEqual(pool["sections"]["market"]["simple"]["starters"], ["Kept?", "Fresh?"])

    def test_gives_up_after_its_rounds(self) -> None:
        pool = pool_of(market_simple=(1, []))

        self.assertEqual(fill(pool, lambda *_: [], rounds=2, report=lambda _: None), 0)

    def test_keeps_only_what_tug_measured_at_the_level(self) -> None:
        pool = pool_of(market_deep=(2, []))
        replies = iter([["Hard?", "Easy?", "Failed?"], ["Hard too?"]])
        measured = {"Hard?": "deep", "Easy?": "simple", "Failed?": None, "Hard too?": "deep"}

        fill(
            pool,
            lambda *_: next(replies),
            lambda texts: {text: measured[text] for text in texts},
            report=lambda _: None,
        )

        self.assertEqual(pool["sections"]["market"]["deep"]["starters"], ["Hard?", "Hard too?"])


class MeasuredLevelTests(unittest.TestCase):
    def test_sorts_tug_work_into_levels(self) -> None:
        def level(sql: int, turns: int, **summary: Any) -> str | None:
            answered = {"outcome": "answered", "limits_reached": []}
            work = {"sql_query_attempts": sql, "bedrock_calls": turns}
            return measured_level({**answered, **work, **summary}, max_sql=12, max_turns=20)

        self.assertEqual(level(2, 3), "simple")
        self.assertEqual(level(6, 10), "deep")
        self.assertIsNone(level(7, 8))
        self.assertIsNone(level(4, 11))
        self.assertIsNone(level(1, 2, outcome="failed"))
        self.assertIsNone(level(1, 2, limits_reached=["model_turns"]))


class WriterTests(unittest.TestCase):
    def test_asks_for_the_section_and_level_without_repeats(self) -> None:
        text = request(pool_of(market_simple=(2, ["Kept?"])), "joined", "deep", 3)

        self.assertIn("Write 3 new starters.", text)
        self.assertIn("About joined.", text)
        self.assertIn("Harder.", text)
        self.assertIn("- Kept?", text)

    def test_reads_the_json_array_in_a_reply(self) -> None:
        self.assertEqual(
            parse_starters('Here:\n```json\n["One?", 2, "Two?"]\n```'), ["One?", "Two?"]
        )
        self.assertEqual(parse_starters("Sorry, no."), [])
        self.assertEqual(parse_starters("[not json]"), [])

    def test_calls_the_model_with_the_data_cached(self) -> None:
        client = MagicMock()
        client.converse.return_value = {
            "output": {"message": {"content": [{"reasoningContent": {}}, {"text": '["One?"]'}]}}
        }
        writer = StarterWriter(client, BedrockModel("fixture", 100, cache_prompt=True), "DATA")

        self.assertEqual(writer(pool_of(), "market", "simple", 1), ["One?"])
        call = client.converse.call_args.kwargs
        self.assertIn("DATA", call["system"][0]["text"])
        self.assertEqual(call["system"][1], {"cachePoint": {"type": "default"}})
        self.assertEqual(call["inferenceConfig"], {"maxTokens": 100})

    def test_lists_each_company_with_its_tickers(self) -> None:
        yaml = """price-corrections:
  - { ticker: JCI, prices-before: 2016-10-31, factor: 0.89490 }
companies:
  - name: "Apple, Inc."
    securities:
      - ticker: AAPL
        sp500-since: 1996-01-02
  - name: Alphabet Inc.
    securities:
      - ticker: GOOGL
      - ticker: GOOG
"""
        self.assertEqual(companies(yaml), ["AAPL Apple, Inc.", "GOOGL GOOG Alphabet Inc."])


if __name__ == "__main__":
    unittest.main()
