import re

from .aws.glue import get_table_metadata
from .aws.guardrails import PROMPT_INJECTION, GuardrailUnavailable
from .deadline import require_time_remaining
from .mc.context import market_data_context
from .mc.instructions import FINAL_ANSWER
from .mc.tools import LATEST_VWAP_TOOL, QUERY_BARS_TOOL, RUN_PYTHON_TOOL, market_data_tools
from .models.semi_hourly_bar.query import MAX_ROWS


THINKING = re.compile(r"<thinking\b[^>]*>.*?(?:</thinking\s*>|\Z)", re.IGNORECASE | re.DOTALL)
MAX_PYTHON_ATTEMPTS = 2


class MarketDataWorkflow:
    def __init__(
        self,
        *,
        glue,
        bedrock,
        guardrails,
        guardrail_threshold,
        max_query_attempts,
        max_model_turns,
        bars,
        logger,
        interpreter=None,
    ):
        if not 0 < guardrail_threshold <= 1:
            raise ValueError("TUG_PROMPT_INJECTION_THRESHOLD must be greater than 0 and at most 1.")
        if max_query_attempts < 1:
            raise ValueError("TUG_MAX_QUERY_ATTEMPTS must be at least 1.")
        if max_model_turns < 2:
            raise ValueError("TUG_MAX_MODEL_TURNS must be at least 2.")
        self.glue = glue
        self.bedrock = bedrock
        self.guardrails = guardrails
        self.guardrail_threshold = guardrail_threshold
        self.max_query_attempts = max_query_attempts
        self.max_model_turns = max_model_turns
        self.bars = bars
        self.logger = logger
        self.interpreter = interpreter
        self.table_name = f"{bars.database}.{bars.table}"
        self.tools = market_data_tools(self.table_name, python_enabled=interpreter is not None)

    def _run_python(self, arguments, evidence, deadline, invocation):
        """Returns (result, attempted). attempted is False for a validation miss, so a
        malformed call doesn't spend one of the model's few Python attempts on nothing."""
        query_ids = arguments.get("query_ids")
        if (
            not isinstance(query_ids, list)
            or not 1 <= len(query_ids) <= 2
            or any(
                not isinstance(query_id, str) or query_id not in evidence for query_id in query_ids
            )
        ):
            error = {"error": "Select one or two Athena query IDs with results from this request."}
            return error, False
        with invocation.measure("code_interpreter"):
            return (
                self.interpreter.run(
                    arguments.get("code"),
                    {query_id: evidence[query_id] for query_id in query_ids},
                    deadline,
                    invocation,
                ),
                True,
            )

    def _query_failure(self, result, invocation):
        query_id = result["query_id"]
        self.logger.warning(
            "Athena query returned no usable results (request_id=%s, query_id=%s, code=%s)",
            invocation.request_id,
            query_id,
            result.pop("failure_code"),
        )
        return f"{result.pop('failure_summary')} Query ID {query_id}."

    def _latest_vwap(self, tool, latest_partition, deadline, invocation):
        ticker = tool.arguments.get("ticker")
        try:
            with invocation.measure("athena"):
                ticker, result = self.bars.latest_regular_bar_vwap(
                    ticker, latest_partition, deadline, invocation
                )
        except ValueError as error:
            return "no_evidence", {"answer": str(error), "query_ids": []}
        if "error" in result:
            failure = self._query_failure(result, invocation)
            return "no_evidence", {
                "answer": f"I couldn't verify an answer. {failure}",
                "query_ids": [],
            }

        query_ids = [result["query_id"]]
        if not result["rows"]:
            return "no_data", {
                "answer": f"No regular-session bars were found for {ticker}.",
                "query_ids": query_ids,
            }

        timestamp, vwap, highest = result["rows"][0]
        bar = f"The latest regular-session 30-minute bar for {ticker} started at {timestamp} UTC."
        if vwap is None:
            return "no_data", {"answer": f"{bar} Its VWAP is missing.", "query_ids": query_ids}
        if vwap != highest:
            return "ambiguous_data", {
                "answer": f"{bar} The source returned conflicting VWAPs.",
                "query_ids": query_ids,
            }
        return "answered", {"answer": f"{bar} Its VWAP was {vwap}.", "query_ids": query_ids}

    def answer(self, prompt, deadline, invocation, *, model):
        require_time_remaining(deadline)
        try:
            with invocation.measure("guardrail"):
                score = self.guardrails.prompt_injection_score(prompt)
        except GuardrailUnavailable as error:
            invocation.record_guardrail(
                PROMPT_INJECTION, decision="unavailable", error_code=error.code
            )
            raise
        require_time_remaining(deadline)
        blocked = score >= self.guardrail_threshold
        invocation.record_guardrail(
            PROMPT_INJECTION, decision="block" if blocked else "allow", score=score
        )
        if blocked:
            return "prompt_blocked", {
                "answer": "I couldn't process that prompt. Try rephrasing it as a market-data question.",
                "query_ids": [],
            }

        with invocation.measure("glue"):
            columns, partitions = get_table_metadata(self.glue, self.bars.database, self.bars.table)
        instructions = market_data_context(
            self.table_name,
            columns,
            partitions,
            max_rows=MAX_ROWS,
            max_query_attempts=self.max_query_attempts,
            python_enabled=self.interpreter is not None,
            max_python_attempts=MAX_PYTHON_ATTEMPTS,
        )
        conversation = self.bedrock.start_conversation(
            prompt, instructions, self.tools, model=model
        )
        evidence = {}
        empty_query_ids = []
        last_failure = None
        model_answer = "I found some results, but the research limit was reached before I could summarize them."
        model_outcome = "query_limit"
        attempts = 0
        python_attempts = 0
        for turn_index in range(self.max_model_turns):
            require_time_remaining(deadline)
            final_turn = (
                attempts >= self.max_query_attempts or turn_index == self.max_model_turns - 1
            )
            if final_turn and not evidence:
                break
            with invocation.measure("bedrock"):
                turn = conversation.next_turn(instruction=FINAL_ANSWER if final_turn else None)
                invocation.record_stop_reason(turn.stop_reason)
            require_time_remaining(deadline)
            if not turn.needs_tools:
                text = THINKING.sub("", turn.text).strip()
                model_answer = text or "The model returned no answer."
                model_outcome = "answered" if text else "no_model_answer"
                break

            if final_turn:
                break
            calls = turn.tool_calls
            if turn_index == 0 and len(calls) == 1 and calls[0].name == LATEST_VWAP_TOOL:
                latest_partition = partitions.latest if partitions is not None else None
                return self._latest_vwap(calls[0], latest_partition, deadline, invocation)
            tool_results = []
            python_calls = []
            for tool in calls:
                # Run every query_bars call in this turn before any run_python call, so a
                # turn that calls both never depends on the model's own ordering of them.
                if tool.name == RUN_PYTHON_TOOL and self.interpreter is not None:
                    python_calls.append(tool)
                    continue
                if tool.name != QUERY_BARS_TOOL or attempts >= self.max_query_attempts:
                    result = {
                        "error": "Tool unavailable. Answer using the results already returned."
                    }
                else:
                    attempts = invocation.record_sql_query_attempt()
                    try:
                        with invocation.measure("athena"):
                            result = self.bars.query_bars(
                                tool.arguments.get("sql"),
                                deadline,
                                invocation,
                                partitions=partitions,
                            )
                    except ValueError as error:
                        result = {"error": str(error)}
                        last_failure = f"Tug rejected the generated SQL. {error}"
                        self.logger.warning(
                            "Rejected generated Athena SQL (request_id=%s)", invocation.request_id
                        )
                    else:
                        query_id = result["query_id"]
                        if "error" in result:
                            last_failure = self._query_failure(result, invocation)
                        elif result["rows"]:
                            evidence[query_id] = result
                        else:
                            empty_query_ids.append(query_id)
                tool_results.append((tool.id, result))
            for tool in python_calls:
                if python_attempts >= MAX_PYTHON_ATTEMPTS:
                    result = {
                        "error": "Tool unavailable. Answer using the results already returned."
                    }
                else:
                    # A validation miss (e.g. an unknown query_id) never reaches the
                    # sandbox, so it doesn't spend one of the model's few attempts.
                    result, attempted = self._run_python(
                        tool.arguments, evidence, deadline, invocation
                    )
                    if attempted:
                        python_attempts += 1
                tool_results.append((tool.id, result))
            conversation.add_tool_results(tool_results)

        if evidence:
            return model_outcome, {"answer": model_answer, "query_ids": list(evidence)}
        if empty_query_ids:
            return "no_data", {
                "answer": "No matching rows were found in the published market data.",
                "query_ids": empty_query_ids,
            }
        if last_failure is None:
            last_failure = "The model did not submit an Athena query."
            self.logger.warning(
                "No Athena query was attempted (request_id=%s, stop_reason=%s)",
                invocation.request_id,
                turn.stop_reason,
            )
        return "no_evidence", {
            "answer": f"I couldn't verify an answer. {last_failure}",
            "query_ids": [],
        }
