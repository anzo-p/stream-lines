import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import partial
from logging import Logger
from typing import Any

from .aws.athena import Athena
from .aws.bedrock import Bedrock, BedrockModel, ToolCall, _Conversation
from .aws.code_interpreter import CodeInterpreter
from .aws.glue import get_tables
from .aws.guardrails import PROMPT_INJECTION, Guardrails, GuardrailUnavailable
from .deadline import require_time_remaining
from .invocation import Invocation
from .model_context.catalog import Catalog
from .model_context.context import market_data_context
from .model_context.datasets.semi_hourly_bar.operations import Bars
from .model_context.datasets.semi_hourly_bar.queries import MAX_ROWS
from .model_context.instructions import FINAL_ANSWER, PYTHON_AFTER_SQL_LIMIT
from .model_context.partitions import Partitions
from .model_context.publication import published_partitions
from .model_context.tools import (
    LATEST_VWAP_TOOL,
    QUERY_BARS_TOOL,
    RUN_PYTHON_TOOL,
    market_data_tools,
)

THINKING = re.compile(r"<thinking\b[^>]*>.*?(?:</thinking\s*>|\Z)", re.IGNORECASE | re.DOTALL)
MAX_PYTHON_ATTEMPTS = 2


@dataclass
class _ResearchState:
    evidence: dict[str, dict[str, Any]] = field(default_factory=dict)
    empty_query_ids: list[str] = field(default_factory=list)
    last_failure: str | None = None
    sql_attempts: int = 0
    python_attempts: int = 0


class MarketDataWorkflow:
    def __init__(
        self,
        *,
        athena: Athena,
        glue: Any,
        bedrock: Bedrock,
        guardrails: Guardrails,
        guardrail_threshold: float,
        max_query_attempts: int,
        max_model_turns: int,
        catalog: Catalog,
        bars: Bars,
        logger: Logger,
        interpreter: CodeInterpreter | None = None,
    ) -> None:
        if not 0 < guardrail_threshold <= 1:
            raise ValueError("TUG_PROMPT_INJECTION_THRESHOLD must be greater than 0 and at most 1.")
        if max_query_attempts < 1:
            raise ValueError("TUG_MAX_QUERY_ATTEMPTS must be at least 1.")
        if max_model_turns < 2:
            raise ValueError("TUG_MAX_MODEL_TURNS must be at least 2.")
        if bars.database != catalog.database or bars.table not in {t.name for t in catalog.tables}:
            raise ValueError(f"{bars.database}.{bars.table} is not a catalog table.")
        self.athena = athena
        self.glue = glue
        self.bedrock = bedrock
        self.guardrails = guardrails
        self.guardrail_threshold = guardrail_threshold
        self.max_query_attempts = max_query_attempts
        self.max_model_turns = max_model_turns
        self.catalog = catalog
        self.bars = bars
        self.logger = logger
        self.interpreter = interpreter
        self.table_name = f"{bars.database}.{bars.table}"
        self.tools = market_data_tools(self.table_name, python_enabled=interpreter is not None)

    def answer(
        self, prompt: str, deadline: float, invocation: Invocation, *, model: BedrockModel
    ) -> tuple[str, dict[str, Any]]:
        if not self._prompt_is_allowed(prompt, deadline, invocation):
            return "prompt_blocked", {
                "answer": "I couldn't process that prompt. Try rephrasing it as a market-data question.",
                "query_ids": [],
            }

        conversation, partitions = self._start_conversation(prompt, invocation, model=model)
        return self._run_research(conversation, partitions, deadline, invocation)

    def _execute_athena_tool(
        self,
        tool: ToolCall,
        partitions: Partitions | None,
        deadline: float,
        invocation: Invocation,
    ) -> dict[str, Any]:
        execute = partial(self.athena.execute, deadline=deadline, invocation=invocation)
        with invocation.measure("athena"):
            if tool.name == LATEST_VWAP_TOOL:
                latest_partition = partitions.latest if partitions is not None else None
                return self.bars.latest_regular_bar_vwap(
                    tool.arguments.get("ticker"), latest_partition, execute=execute
                )
            return self.bars.query_bars(
                tool.arguments.get("sql"), execute=execute, partitions=partitions
            )

    def _execute_tool_calls(
        self,
        calls: Sequence[ToolCall],
        state: _ResearchState,
        partitions: Partitions | None,
        deadline: float,
        invocation: Invocation,
    ) -> list[tuple[str, dict[str, Any]]]:
        unavailable = "Tool unavailable. Answer using the results already returned."
        results = []
        python_calls = []
        for tool in calls:
            # Run Athena first so Python can use results from this turn.
            if tool.name == RUN_PYTHON_TOOL and self.interpreter is not None:
                python_calls.append(tool)
                continue
            if (
                tool.name in (QUERY_BARS_TOOL, LATEST_VWAP_TOOL)
                and state.sql_attempts < self.max_query_attempts
            ):
                result = self._run_query(tool, state, partitions, deadline, invocation)
            else:
                result = {"error": unavailable}
            results.append((tool.id, result))

        for tool in python_calls:
            if state.python_attempts < MAX_PYTHON_ATTEMPTS:
                result, attempted = self._run_python(
                    tool.arguments, state.evidence, deadline, invocation
                )
                if attempted:
                    state.python_attempts += 1
            else:
                result = {"error": unavailable}
            results.append((tool.id, result))
        return results

    def _latest_vwap(
        self,
        tool: ToolCall,
        partitions: Partitions | None,
        deadline: float,
        invocation: Invocation,
    ) -> tuple[str, dict[str, Any]]:
        try:
            result = self._execute_athena_tool(tool, partitions, deadline, invocation)
        except ValueError as error:
            return "no_evidence", {"answer": str(error), "query_ids": []}
        if "error" in result:
            failure = self._query_failure(result, invocation)
            return "no_evidence", {
                "answer": f"I couldn't verify an answer. {failure}",
                "query_ids": [],
            }

        query_ids = [result["query_id"]]
        status = result["status"]
        ticker = result["ticker"]
        if status == "no_bar":
            return "no_data", {
                "answer": f"No regular-session bars were found for {ticker}.",
                "query_ids": query_ids,
            }

        timestamp = result["bar_start_utc"]
        bar = f"The latest regular-session 30-minute bar for {ticker} started at {timestamp} UTC."
        if status == "missing_vwap":
            return "no_data", {"answer": f"{bar} Its VWAP is missing.", "query_ids": query_ids}
        if status == "conflicting_vwap":
            return "ambiguous_data", {
                "answer": f"{bar} The source returned conflicting VWAPs.",
                "query_ids": query_ids,
            }
        return "answered", {
            "answer": f"{bar} Its VWAP was {result['vwap']}.",
            "query_ids": query_ids,
        }

    def _prompt_is_allowed(self, prompt: str, deadline: float, invocation: Invocation) -> bool:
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
        return not blocked

    def _query_failure(self, result: dict[str, Any], invocation: Invocation) -> str:
        query_id = result["query_id"]
        self.logger.warning(
            "Athena query returned no usable results (request_id=%s, query_id=%s, code=%s)",
            invocation.request_id,
            query_id,
            result.pop("failure_code"),
        )
        return f"{result.pop('failure_summary')} Query ID {query_id}."

    def _run_python(
        self,
        arguments: dict[str, Any],
        evidence: dict[str, dict[str, Any]],
        deadline: float,
        invocation: Invocation,
    ) -> tuple[dict[str, Any], bool]:
        """Returns (result, attempted). attempted is False for a validation miss, so a
        malformed call doesn't spend one of the model's few Python attempts on nothing."""
        query_ids = arguments.get("query_ids")
        if (
            not isinstance(query_ids, list)
            or not 1 <= len(query_ids) <= 2
            or any(
                not isinstance(query_id, str) or "rows" not in evidence.get(query_id, {})
                for query_id in query_ids
            )
        ):
            error = {"error": "Select one or two query_bars IDs with rows from this request."}
            return error, False
        with invocation.measure("code_interpreter"):
            # The dispatcher checks that the interpreter is enabled.
            return (
                self.interpreter.run(  # type: ignore[union-attr]
                    arguments.get("code"),
                    {query_id: evidence[query_id] for query_id in query_ids},
                    deadline,
                    invocation,
                ),
                True,
            )

    def _run_query(
        self,
        tool: ToolCall,
        state: _ResearchState,
        partitions: Partitions | None,
        deadline: float,
        invocation: Invocation,
    ) -> dict[str, Any]:
        state.sql_attempts = invocation.record_sql_query_attempt()
        try:
            result = self._execute_athena_tool(tool, partitions, deadline, invocation)
        except ValueError as error:
            state.last_failure = str(error)
            if tool.name == QUERY_BARS_TOOL:
                state.last_failure = f"Tug rejected the generated SQL. {error}"
                self.logger.warning(
                    "Rejected generated Athena SQL (request_id=%s)", invocation.request_id
                )
            return {"error": str(error)}

        query_id = result["query_id"]
        if "error" in result:
            state.last_failure = self._query_failure(result, invocation)
        elif tool.name == LATEST_VWAP_TOOL or result["rows"]:
            state.evidence[query_id] = result
        else:
            state.empty_query_ids.append(query_id)
        return result

    def _run_research(
        self,
        conversation: _Conversation,
        partitions: Partitions | None,
        deadline: float,
        invocation: Invocation,
    ) -> tuple[str, dict[str, Any]]:
        state = _ResearchState()
        model_answer = "I found some results, but the research limit was reached before I could summarize them."
        model_outcome = "query_limit"
        for turn_index in range(self.max_model_turns):
            require_time_remaining(deadline)
            sql_exhausted = state.sql_attempts >= self.max_query_attempts
            python_available = (
                self.interpreter is not None
                and state.python_attempts < MAX_PYTHON_ATTEMPTS
                and any("rows" in result for result in state.evidence.values())
            )
            final_turn = (
                sql_exhausted and not python_available
            ) or turn_index == self.max_model_turns - 1
            if final_turn and not state.evidence:
                break
            instruction: str | None = None
            if final_turn:
                instruction = FINAL_ANSWER
            elif sql_exhausted:
                instruction = PYTHON_AFTER_SQL_LIMIT
            with invocation.measure("bedrock"):
                turn = conversation.next_turn(instruction=instruction)
                invocation.record_stop_reason(turn.stop_reason)
            require_time_remaining(deadline)
            if not turn.needs_tools:
                text = THINKING.sub("", turn.text).strip()
                if turn.hit_output_limit:
                    answer = "The model reached its output limit before it could finish the answer."
                    query_ids = list(state.evidence) or state.empty_query_ids
                    if text and state.evidence:
                        answer += f"\n\n**Partial answer**\n\n{text}"
                    elif not query_ids and state.last_failure:
                        answer += f" {state.last_failure}"
                    return "model_output_limit", {"answer": answer, "query_ids": query_ids}
                model_answer = text or "The model returned no answer."
                model_outcome = "answered" if text else "no_model_answer"
                break

            if final_turn:
                break
            calls = turn.tool_calls
            if turn_index == 0 and len(calls) == 1 and calls[0].name == LATEST_VWAP_TOOL:
                return self._latest_vwap(calls[0], partitions, deadline, invocation)
            tool_results = self._execute_tool_calls(calls, state, partitions, deadline, invocation)
            conversation.add_tool_results(tool_results)

        if state.evidence:
            return model_outcome, {"answer": model_answer, "query_ids": list(state.evidence)}
        if state.empty_query_ids:
            return "no_data", {
                "answer": "No matching rows were found in the published market data.",
                "query_ids": state.empty_query_ids,
            }
        last_failure = state.last_failure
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

    def _start_conversation(
        self, prompt: str, invocation: Invocation, *, model: BedrockModel
    ) -> tuple[_Conversation, Partitions]:
        with invocation.measure("glue"):
            glue_tables = get_tables(
                self.glue, self.catalog.database, [table.name for table in self.catalog.tables]
            )
        # Raises CatalogMismatch when Glue disagrees with the protocol.
        partitions = published_partitions(self.catalog, glue_tables)[self.bars.table]
        table = self.catalog.table(self.bars.table)
        columns = [(column.name, column.glue_type) for column in table.columns]
        columns.append((table.partition_key, "string"))
        instructions = market_data_context(
            self.table_name,
            columns,
            partitions,
            tools=self.tools,
            max_rows=MAX_ROWS,
            max_query_attempts=self.max_query_attempts,
            max_python_attempts=MAX_PYTHON_ATTEMPTS,
        )
        conversation = self.bedrock.start_conversation(
            prompt, instructions, self.tools, model=model
        )
        return conversation, partitions
