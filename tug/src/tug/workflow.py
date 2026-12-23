import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from functools import partial
from logging import Logger
from threading import Lock
from time import monotonic
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from .aws.athena import Athena, ResultTooLarge
from .aws.bedrock import Bedrock, BedrockModel, Conversation, ToolCall
from .aws.code_interpreter import CodeInterpreter
from .aws.glue import get_tables
from .aws.guardrails import PROMPT_INJECTION, Guardrails, GuardrailUnavailable
from .aws.live_settings import LiveSettingsParameter
from .aws.memory import PreferenceMemory
from .conversation import Turn
from .deadline import RequestStopped, require_time_remaining
from .invocation import Invocation
from .markup import has_markup, without_markup
from .model_context.catalog import DescriptionStyle
from .model_context.context import equity_research_context
from .model_context.instructions import (
    EARLIER_TURNS,
    FINAL_ANSWER,
    MARKDOWN_ONLY,
    PREFERENCES,
    PYTHON_AFTER_SQL_LIMIT,
)
from .model_context.partitions import Partitions
from .model_context.publication import published_partitions
from .model_context.sql.guard import MAX_RESULT_ROWS
from .model_context.sql.tables import MAX_SHOWN_ROWS, AthenaTables
from .model_context.tools import (
    QUERY_ATHENA_TOOL,
    RUN_PYTHON_TOOL,
    equity_research_tools,
)

# Glue changes only when a service publishes, so a read serves the requests of a few minutes.
PUBLISHED_TABLES_MAX_AGE_SECONDS = 300
# Room for the memory client's timeouts, so that keeping the answer never makes it late.
MEMORY_CALL_SECONDS = 10
THINKING = re.compile(r"<thinking\b[^>]*>.*?(?:</thinking\s*>|\Z)", re.IGNORECASE | re.DOTALL)


def _require_to_go_on(deadline: float, invocation: Invocation) -> None:
    """Raises when the request has ended or its time has run out."""
    if invocation.stopped:
        raise RequestStopped
    require_time_remaining(deadline)


class Limit(Enum):
    """A limit of one request, by the progress update that tells it has been reached."""

    MODEL_TURNS = "No more model turns available"
    QUERY_ATTEMPTS = "No more queries available"
    PYTHON_SESSIONS = "No more Python sessions available"


@dataclass
class _ResearchState:
    evidence: dict[str, dict[str, Any]] = field(default_factory=dict)
    empty_query_ids: list[str] = field(default_factory=list)
    last_failure: str | None = None
    sql_attempts: int = 0
    python_sessions: int = 0
    asked_for_markdown: bool = False


class EquityResearchWorkflow:
    def __init__(
        self,
        *,
        athena: Athena,
        glue: Any,
        bedrock: Bedrock,
        guardrails: Guardrails,
        guardrail_threshold: float,
        max_query_attempts: int,
        max_python_sessions: int,
        max_model_turns: int,
        tables: AthenaTables,
        logger: Logger,
        interpreter: CodeInterpreter | None = None,
        memory: PreferenceMemory | None = None,
        live_settings: LiveSettingsParameter | None = None,
    ) -> None:
        if not 0 < guardrail_threshold <= 1:
            raise ValueError("TUG_PROMPT_INJECTION_THRESHOLD must be greater than 0 and at most 1.")
        if max_query_attempts < 1:
            raise ValueError("TUG_MAX_QUERY_ATTEMPTS must be at least 1.")
        if max_python_sessions < 1:
            raise ValueError("TUG_MAX_PYTHON_SESSIONS must be at least 1.")
        if max_model_turns < 2:
            raise ValueError("TUG_MAX_MODEL_TURNS must be at least 2.")
        self.athena = athena
        self.glue = glue
        self.bedrock = bedrock
        self.guardrails = guardrails
        self.guardrail_threshold = guardrail_threshold
        self.max_query_attempts = max_query_attempts
        self.max_python_sessions = max_python_sessions
        self.max_model_turns = max_model_turns
        self.tables = tables
        self.logger = logger
        self.interpreter = interpreter
        self.memory = memory
        self.live_settings = live_settings or LiveSettingsParameter()
        self.tools = equity_research_tools(tables.catalog, python_enabled=interpreter is not None)
        self._published: dict[str, Partitions] = {}
        self._published_read_at: float | None = None
        self._published_lock = Lock()

    def answer(
        self,
        prompt: str,
        deadline: float,
        invocation: Invocation,
        *,
        model: BedrockModel,
        turns: Sequence[Turn] = (),
        actor_id: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Answers as the user that actor_id names, with their preferences, or as no one in
        particular without it."""
        settings = self.live_settings.current()
        invocation.data_descriptions = settings.data_descriptions
        preferences = self._recall_preferences(actor_id, prompt, deadline, invocation)
        if not self.prompt_is_allowed(
            prompt, deadline, invocation, turns=turns, beside_prompt=preferences
        ):
            return "prompt_blocked", {
                "answer": "I couldn't process that prompt. Try rephrasing it as an equity research question.",
                "query_ids": [],
            }

        conversation, published = self._start_conversation(
            prompt,
            invocation,
            model=model,
            turns=turns,
            preferences=preferences,
            style=settings.data_descriptions,
        )
        outcome, reply = self._run_research(conversation, published, deadline, invocation)
        self._report_token_usage(invocation)
        if outcome == "answered" and actor_id is not None:
            self._keep_for_preferences(actor_id, prompt, reply["answer"], deadline, invocation)
        return outcome, reply

    def _recall_preferences(
        self, actor_id: str | None, prompt: str, deadline: float, invocation: Invocation
    ) -> list[str]:
        """The user's preferences closest to the prompt. Without them Tug still answers, so a
        memory that fails only costs a warning."""
        if self.memory is None or actor_id is None:
            return []
        _require_to_go_on(deadline, invocation)
        try:
            with invocation.measure("memory"):
                preferences = self.memory.preferences(actor_id, prompt)
        except (BotoCoreError, ClientError) as error:
            self.logger.warning(
                "Could not recall preferences (request_id=%s, code=%s)",
                invocation.request_id,
                _aws_error_code(error),
            )
            return []
        invocation.preferences_used = len(preferences)
        if preferences:
            count = len(preferences)
            noun = "preference" if count == 1 else "preferences"
            invocation.report_progress(f"Using {count} {noun} from earlier questions")
        return preferences

    def _keep_for_preferences(
        self, actor_id: str, prompt: str, answer: str, deadline: float, invocation: Invocation
    ) -> None:
        if self.memory is None or deadline - monotonic() < MEMORY_CALL_SECONDS:
            return
        try:
            with invocation.measure("memory"):
                self.memory.keep(actor_id, prompt, answer)
        except (BotoCoreError, ClientError) as error:
            self.logger.warning(
                "Could not keep the answer for preferences (request_id=%s, code=%s)",
                invocation.request_id,
                _aws_error_code(error),
            )
            return
        invocation.kept_in_memory = True

    def _report_token_usage(self, invocation: Invocation) -> None:
        calls, usage = invocation.bedrock_calls, invocation.token_usage
        if not calls:
            return
        update = f"Used {usage.total:,} tokens in {calls} model {'call' if calls == 1 else 'calls'}"
        if usage.cache_read:
            update += f", {usage.cache_read:,} of them from the cache"
        invocation.report_progress(update)

    def _execute_athena_tool(
        self,
        tool: ToolCall,
        published: Mapping[str, Partitions],
        deadline: float,
        invocation: Invocation,
    ) -> dict[str, Any]:
        execute = partial(self.athena.execute, deadline=deadline, invocation=invocation)
        with invocation.measure("athena"):
            return self.tables.query(
                tool.arguments.get("sql"), execute=execute, published=published
            )

    def _execute_tool_calls(
        self,
        calls: Sequence[ToolCall],
        state: _ResearchState,
        published: Mapping[str, Partitions],
        deadline: float,
        invocation: Invocation,
    ) -> list[tuple[str, dict[str, Any]]]:
        unavailable = "Tool unavailable. Answer using the results already returned."
        results = []
        python_calls = []
        for tool in calls:
            _require_to_go_on(deadline, invocation)
            # Run Athena first so Python can use results from this turn.
            if tool.name == RUN_PYTHON_TOOL and self.interpreter is not None:
                python_calls.append(tool)
                continue
            if tool.name == QUERY_ATHENA_TOOL and state.sql_attempts < self.max_query_attempts:
                result = self._run_query(tool, state, published, deadline, invocation)
                if state.sql_attempts == self.max_query_attempts:
                    self._reach_limit(Limit.QUERY_ATTEMPTS, invocation)
            else:
                result = {"error": unavailable}
            results.append((tool.id, result))

        for tool in python_calls:
            _require_to_go_on(deadline, invocation)
            if state.python_sessions < self.max_python_sessions:
                result, attempted = self._run_python(
                    tool.arguments, state.evidence, deadline, invocation
                )
                if attempted:
                    state.python_sessions += 1
                    if state.python_sessions == self.max_python_sessions:
                        self._reach_limit(Limit.PYTHON_SESSIONS, invocation)
            else:
                result = {"error": unavailable}
            results.append((tool.id, result))
        return results

    def _reach_limit(self, limit: Limit, invocation: Invocation) -> None:
        name = limit.name.lower()
        invocation.record_limit_reached(name)
        self.logger.warning("Reached the %s limit (request_id=%s)", name, invocation.request_id)
        invocation.report_progress(limit.value)

    def prompt_is_allowed(
        self,
        prompt: str,
        deadline: float,
        invocation: Invocation,
        *,
        turns: Sequence[Turn] = (),
        beside_prompt: Sequence[str] = (),
    ) -> bool:
        """Screens the prompt together with the turns before it and the texts beside it, which all
        come from the user."""
        _require_to_go_on(deadline, invocation)
        invocation.report_progress("Checking the prompt")
        try:
            with invocation.measure("guardrail"):
                score = self.guardrails.prompt_injection_score(
                    prompt, turns=turns, beside_prompt=beside_prompt
                )
        except GuardrailUnavailable as error:
            invocation.record_guardrail(
                PROMPT_INJECTION, decision="unavailable", error_code=error.code
            )
            raise
        _require_to_go_on(deadline, invocation)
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
        malformed call doesn't spend one of the model's few Python sessions on nothing."""
        query_ids = arguments.get("query_ids")
        if (
            not isinstance(query_ids, list)
            or not 1 <= len(query_ids) <= 2
            or any(
                not isinstance(query_id, str) or "rows" not in evidence.get(query_id, {})
                for query_id in query_ids
            )
        ):
            self.logger.warning(
                "Rejected Python query IDs (request_id=%s, query_ids=%.200r, available=%s)",
                invocation.request_id,
                query_ids,
                list(evidence),
            )
            invocation.report_progress("The Python call was rejected")
            error = {
                "error": f"Select one or two {QUERY_ATHENA_TOOL} IDs with rows from this request."
            }
            return error, False
        invocation.report_progress("Running Python")
        try:
            with invocation.measure("athena"):
                results = {
                    query_id: self.athena.full_result(query_id, max_rows=MAX_RESULT_ROWS)
                    for query_id in query_ids
                }
        except ResultTooLarge:
            too_large = "The query result is too large for Python."
            invocation.report_progress(too_large.rstrip("."))
            return {"error": f"{too_large} Select fewer rows or columns."}, False
        with invocation.measure("code_interpreter"):
            # The dispatcher checks that the interpreter is enabled.
            result = self.interpreter.run(  # type: ignore[union-attr]
                arguments.get("code"),
                results,
                deadline,
                invocation,
            )
        invocation.report_progress("Python failed" if "error" in result else "Python finished")
        return result, True

    def _run_query(
        self,
        tool: ToolCall,
        state: _ResearchState,
        published: Mapping[str, Partitions],
        deadline: float,
        invocation: Invocation,
    ) -> dict[str, Any]:
        state.sql_attempts = invocation.record_sql_query_attempt()
        query = f"Query {state.sql_attempts}"
        invocation.report_progress(f"Running query {state.sql_attempts}")
        try:
            result = self._execute_athena_tool(tool, published, deadline, invocation)
        except ValueError as error:
            state.last_failure = f"The generated SQL was rejected. {error}"
            self.logger.warning(
                "Rejected generated Athena SQL (request_id=%s)", invocation.request_id
            )
            invocation.report_progress(f"{query} was rejected")
            return {"error": str(error)}

        query_id = result["query_id"]
        if "error" in result:
            state.last_failure = self._query_failure(result, invocation)
            invocation.report_progress(f"{query} failed")
        elif result["rows"]:
            state.evidence[query_id] = result
            invocation.report_progress(f"{query} returned {_row_count(result)}")
        else:
            state.empty_query_ids.append(query_id)
            invocation.report_progress(f"{query} found nothing")
        return result

    def _run_research(
        self,
        conversation: Conversation,
        published: Mapping[str, Partitions],
        deadline: float,
        invocation: Invocation,
    ) -> tuple[str, dict[str, Any]]:
        state = _ResearchState()
        model_answer = "I found some results, but the research limit was reached before I could summarize them."
        model_outcome = "query_limit"
        revising_answer = False
        for turn_index in range(self.max_model_turns):
            _require_to_go_on(deadline, invocation)
            last_model_turn = turn_index == self.max_model_turns - 1
            if last_model_turn:
                self._reach_limit(Limit.MODEL_TURNS, invocation)
            sql_exhausted = state.sql_attempts >= self.max_query_attempts
            python_available = (
                self.interpreter is not None
                and state.python_sessions < self.max_python_sessions
                and any("rows" in result for result in state.evidence.values())
            )
            final_turn = (sql_exhausted and not python_available) or last_model_turn
            if final_turn and not state.evidence:
                break
            instruction: str | None = None
            # A turn that revises the answer already has its instruction.
            if not revising_answer:
                if final_turn:
                    instruction = FINAL_ANSWER
                elif sql_exhausted:
                    instruction = PYTHON_AFTER_SQL_LIMIT
            invocation.report_progress(f"Asking {conversation.model_name}")
            asked_at = monotonic()
            with invocation.measure("bedrock"):
                turn = conversation.next_turn(
                    deadline,
                    instruction=instruction,
                    report_progress=invocation.report_progress,
                )
                invocation.record_stop_reason(turn.stop_reason)
                invocation.record_token_usage(turn.usage)
            revising_answer = False
            invocation.report_progress(f"The model replied after {monotonic() - asked_at:.0f} s")
            _require_to_go_on(deadline, invocation)
            if not turn.needs_tools:
                text = THINKING.sub("", turn.text).strip()
                if turn.hit_output_limit:
                    answer = "The model reached its output limit before it could finish the answer."
                    query_ids = list(state.evidence) or state.empty_query_ids
                    if text and state.evidence:
                        answer += f"\n\n**Partial answer**\n\n{without_markup(text)}"
                    elif not query_ids and state.last_failure:
                        answer += f" {state.last_failure}"
                    return "model_output_limit", {"answer": answer, "query_ids": query_ids}
                if has_markup(text):
                    if state.evidence and not state.asked_for_markdown and not last_model_turn:
                        state.asked_for_markdown = True
                        revising_answer = True
                        invocation.record_answer_markup("rewrite_requested")
                        invocation.report_progress(
                            "The answer had HTML, SVG or an image, so asking for Markdown"
                        )
                        conversation.ask_to_revise(text, MARKDOWN_ONLY)
                        # In case the next turn brings no answer.
                        model_answer, model_outcome = without_markup(text), "answered"
                        continue
                    invocation.record_answer_markup("removed")
                    text = without_markup(text)
                model_answer = text or "The model returned no answer."
                model_outcome = "answered" if text else "no_model_answer"
                break

            if final_turn:
                break
            tool_results = self._execute_tool_calls(
                turn.tool_calls, state, published, deadline, invocation
            )
            conversation.add_tool_results(tool_results)

        if state.evidence:
            return model_outcome, {"answer": model_answer, "query_ids": list(state.evidence)}
        if state.empty_query_ids:
            return "no_data", {
                "answer": "No matching rows were found in the published equity research data.",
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

    def published_tables(self, invocation: Invocation) -> dict[str, Partitions]:
        """What Glue publishes, read again once older than PUBLISHED_TABLES_MAX_AGE_SECONDS.
        Raises CatalogMismatch when Glue disagrees with the protocol, and then keeps nothing."""
        catalog = self.tables.catalog
        with self._published_lock:
            read_at = self._published_read_at
            if read_at is None or monotonic() - read_at >= PUBLISHED_TABLES_MAX_AGE_SECONDS:
                with invocation.measure("glue"):
                    names = [table.name for table in catalog.tables]
                    glue_tables = get_tables(self.glue, catalog.database, names)
                self._published = published_partitions(catalog, glue_tables)
                self._published_read_at = monotonic()
            return self._published

    def _start_conversation(
        self,
        prompt: str,
        invocation: Invocation,
        *,
        model: BedrockModel,
        turns: Sequence[Turn],
        preferences: Sequence[str],
        style: DescriptionStyle,
    ) -> tuple[Conversation, dict[str, Partitions]]:
        published = self.published_tables(invocation)
        instructions = equity_research_context(
            self.tables.catalog,
            published,
            style=style,
            tools=self.tools,
            max_rows=MAX_SHOWN_ROWS,
            max_query_attempts=self.max_query_attempts,
            max_python_sessions=self.max_python_sessions,
        )
        conversation = self.bedrock.start_conversation(
            prompt,
            instructions,
            self.tools,
            model=model,
            turns=turns,
            # With the prompt, so that every question shares the instructions that Bedrock caches.
            beside_prompt=[
                *([EARLIER_TURNS] if turns else []),
                *([_preferences_text(preferences)] if preferences else []),
            ],
        )
        return conversation, published


def _preferences_text(preferences: Sequence[str]) -> str:
    """The user's preferences, as the model reads them beside the prompt."""
    return "\n".join([PREFERENCES, *(f"- {preference}" for preference in preferences)])


def _aws_error_code(error: BotoCoreError | ClientError) -> str:
    if isinstance(error, ClientError):
        return str(error.response.get("Error", {}).get("Code", type(error).__name__))
    return type(error).__name__


def _row_count(result: dict[str, Any]) -> str:
    count = len(result["rows"])
    if result.get("truncated"):
        return f"more than {count} rows"
    return "1 row" if count == 1 else f"{count} rows"
