from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from functools import partial
from logging import Logger
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from .aws.athena import Athena, QueryFailure, QueryResult, QueryRows, ResultTooLarge
from .aws.bedrock import Bedrock, BedrockModel, Conversation, ToolCall
from .aws.code_interpreter import CodeInterpreter
from .aws.errors import aws_error_code
from .aws.live_settings import LiveSettings, LiveSettingsParameter
from .aws.memory import PreferenceMemory
from .conversation import Turn
from .invocation import Invocation
from .markup import has_markup, without_markup
from .model_context.context import equity_research_context
from .model_context.guidance import Guidance
from .model_context.instructions import (
    EARLIER_TURNS,
    FINAL_ANSWER,
    MARKDOWN_ONLY,
    PREFERENCES,
    PYTHON_AFTER_SQL_LIMIT,
    budget_left,
)
from .model_context.partitions import Partitions
from .model_context.sql.guard import MAX_RESULT_ROWS
from .model_context.sql.tables import MAX_SHOWN_BYTES, MAX_SHOWN_ROWS, AthenaTables
from .model_context.tools import (
    QUERY_ATHENA_TOOL,
    RUN_PYTHON_TOOL,
    equity_research_tools,
)
from .model_turn import ask_model
from .prompt_screen import PromptScreen
from .published_tables import PublishedTables

# Room for the memory client's timeouts, so that keeping the answer never makes it late.
MEMORY_CALL_SECONDS = 10


class Limit(Enum):
    """A limit of one request, by the progress update that tells it has been reached."""

    MODEL_TURNS = "No more model turns available"
    QUERY_ATTEMPTS = "No more queries available"
    PYTHON_SESSIONS = "No more Python sessions available"


@dataclass
class _ResearchState:
    evidence: dict[str, QueryRows] = field(default_factory=dict)
    found_no_rows: bool = False
    last_failure: str | None = None
    sql_attempts: int = 0
    python_sessions: int = 0
    asked_for_markdown: bool = False
    told_of_sql_limit: bool = False
    last_stop_reason: str | None = None
    # The answer so far, for when the turns run out before the model gives one.
    outcome: str = "query_limit"
    answer: str = (
        "I found some results, but the research limit was reached before I could summarize them."
    )


class EquityResearchWorkflow:
    def __init__(
        self,
        *,
        athena: Athena,
        bedrock: Bedrock,
        prompt_screen: PromptScreen,
        published_tables: PublishedTables,
        tables: AthenaTables,
        logger: Logger,
        interpreter: CodeInterpreter | None = None,
        memory: PreferenceMemory | None = None,
        live_settings: LiveSettingsParameter | None = None,
    ) -> None:
        self.athena = athena
        self.bedrock = bedrock
        self.prompt_screen = prompt_screen
        self.published_tables = published_tables
        self.tables = tables
        self.logger = logger
        self.interpreter = interpreter
        self.memory = memory
        self.live_settings = live_settings or LiveSettingsParameter()
        self.tools = equity_research_tools(tables.catalog, python_enabled=interpreter is not None)

    def answer(
        self,
        prompt: str,
        invocation: Invocation,
        *,
        model: BedrockModel,
        turns: Sequence[Turn] = (),
        actor_id: str | None = None,
        guidance: Guidance | None = None,
    ) -> tuple[str, str]:
        """The outcome and the answer, as the user that actor_id names, with their preferences,
        or as no one in particular without it. Without guidance, the live setting chooses."""
        settings = self.live_settings.current()
        guidance = guidance or settings.guidance
        invocation.guidance = guidance.value
        invocation.report_guidance(guidance.value)
        preferences = self._recall_preferences(actor_id, prompt, invocation)
        if not self.prompt_screen.allows(
            prompt, invocation, turns=turns, beside_prompt=preferences
        ):
            return (
                "prompt_blocked",
                "I couldn't process that prompt. Try rephrasing it as an equity research question.",
            )

        conversation, published = self._start_conversation(
            prompt,
            invocation,
            model=model,
            turns=turns,
            preferences=preferences,
            settings=settings,
            guidance=guidance,
        )
        outcome, answer = self._run_research(conversation, published, settings, invocation)
        self._report_token_usage(invocation)
        if outcome == "answered" and actor_id is not None:
            self._keep_for_preferences(actor_id, prompt, answer, invocation)
        return outcome, answer

    def _recall_preferences(
        self, actor_id: str | None, prompt: str, invocation: Invocation
    ) -> list[str]:
        """The user's preferences closest to the prompt. Without them Tug still answers, so a
        memory that fails only costs a warning."""
        if self.memory is None or actor_id is None:
            return []
        invocation.require_to_go_on()
        try:
            with invocation.measure("memory"):
                preferences = self.memory.preferences(actor_id, prompt)
        except (BotoCoreError, ClientError) as error:
            self.logger.warning(
                "Could not recall preferences (request_id=%s, code=%s)",
                invocation.request_id,
                aws_error_code(error),
            )
            return []
        invocation.preferences_used = len(preferences)
        if preferences:
            count = len(preferences)
            noun = "preference" if count == 1 else "preferences"
            invocation.report_progress(f"Using {count} {noun} from earlier questions")
        return preferences

    def _keep_for_preferences(
        self, actor_id: str, prompt: str, answer: str, invocation: Invocation
    ) -> None:
        if self.memory is None or invocation.seconds_left() < MEMORY_CALL_SECONDS:
            return
        try:
            with invocation.measure("memory"):
                self.memory.keep(actor_id, prompt, answer)
        except (BotoCoreError, ClientError) as error:
            self.logger.warning(
                "Could not keep the answer for preferences (request_id=%s, code=%s)",
                invocation.request_id,
                aws_error_code(error),
            )
            return
        invocation.kept_in_memory = True

    def _report_token_usage(self, invocation: Invocation) -> None:
        calls, usage = invocation.bedrock_calls, invocation.token_usage
        if not calls:
            return
        update = (
            f"{calls} model {'call' if calls == 1 else 'calls'}: {usage.new_input:,} tokens in, "
            f"{usage.output:,} out"
        )
        if usage.cache_read:
            update += f", {usage.cache_read:,} from cache"
        invocation.report_progress(update)

    def _execute_athena_tool(
        self,
        tool: ToolCall,
        published: Mapping[str, Partitions],
        invocation: Invocation,
    ) -> QueryResult:
        execute = partial(self.athena.execute, invocation=invocation)
        with invocation.measure("athena"):
            return self.tables.query(
                tool.arguments.get("sql"), execute=execute, published=published
            )

    def _execute_tool_calls(
        self,
        calls: Sequence[ToolCall],
        state: _ResearchState,
        published: Mapping[str, Partitions],
        settings: LiveSettings,
        invocation: Invocation,
    ) -> list[tuple[str, dict[str, Any]]]:
        unavailable = "Tool unavailable. Answer using the results already returned."
        results = []
        python_calls = []
        for tool in calls:
            invocation.require_to_go_on()
            # Run Athena first so Python can use results from this turn.
            if tool.name == RUN_PYTHON_TOOL and self.interpreter is not None:
                python_calls.append(tool)
                continue
            if tool.name == QUERY_ATHENA_TOOL and state.sql_attempts < settings.max_query_attempts:
                result = self._run_query(
                    tool, state, published, settings.max_query_attempts, invocation
                )
                if state.sql_attempts == settings.max_query_attempts:
                    self._reach_limit(Limit.QUERY_ATTEMPTS, invocation)
            else:
                result = {"error": unavailable}
            results.append((tool.id, result))

        for tool in python_calls:
            invocation.require_to_go_on()
            if state.python_sessions < settings.max_python_sessions:
                result, attempted = self._run_python(
                    tool.arguments,
                    state.evidence,
                    state.python_sessions + 1,
                    settings.max_python_sessions,
                    invocation,
                )
                if attempted:
                    state.python_sessions += 1
                    if state.python_sessions == settings.max_python_sessions:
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

    def _query_failure(self, failure: QueryFailure, invocation: Invocation) -> str:
        self.logger.warning(
            "Athena query returned no usable results (request_id=%s, query_id=%s, code=%s)",
            invocation.request_id,
            failure.query_id,
            failure.code,
        )
        return f"{failure.summary} Query ID {failure.query_id}."

    def _run_python(
        self,
        arguments: dict[str, Any],
        evidence: Mapping[str, QueryRows],
        session_number: int,
        max_python_sessions: int,
        invocation: Invocation,
    ) -> tuple[dict[str, Any], bool]:
        """Returns (result, attempted). attempted is False for a validation miss, so a
        malformed call doesn't spend one of the model's few Python sessions on nothing."""
        code = arguments.get("code")
        query_ids = arguments.get("query_ids")
        with_rows = list(evidence)
        if query_ids is None and isinstance(code, str) and with_rows:
            named = [query_id for query_id in with_rows if query_id in code]
            query_ids = named or with_rows[-1:]
            self.logger.warning(
                "Python call without query_ids gets %s, %s (request_id=%s)",
                query_ids,
                "named in its code" if named else "the latest result",
                invocation.request_id,
            )
        if (
            not isinstance(query_ids, list)
            or not 1 <= len(query_ids) <= 2
            or any(query_id not in with_rows for query_id in query_ids)
        ):
            self.logger.warning(
                "Rejected Python query IDs (request_id=%s, query_ids=%.200r, available=%s, "
                "input_keys=%s)",
                invocation.request_id,
                query_ids,
                with_rows,
                sorted(arguments),
            )
            invocation.report_progress("The Python call was rejected")
            if not arguments:
                error = (
                    f"The {RUN_PYTHON_TOOL} input arrived empty, perhaps because it wasn't valid "
                    "JSON. Send code and query_ids again, with any backslashes, quotes and line "
                    "breaks inside code escaped."
                )
            else:
                choices = ", ".join(with_rows) or f"none yet, so run {QUERY_ATHENA_TOOL} first"
                error = (
                    f"Pass query_ids with one or two {QUERY_ATHENA_TOOL} IDs that have rows: "
                    f"{choices}."
                )
            return {"error": error}, False
        invocation.report_progress(
            f"Running Python session {session_number} (max {max_python_sessions})"
        )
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
                code, results, invocation
            )
        invocation.report_progress("Python failed" if "error" in result else "Python finished")
        return result, True

    def _run_query(
        self,
        tool: ToolCall,
        state: _ResearchState,
        published: Mapping[str, Partitions],
        max_query_attempts: int,
        invocation: Invocation,
    ) -> dict[str, Any]:
        state.sql_attempts = invocation.record_sql_query_attempt()
        query = f"Query {state.sql_attempts}"
        invocation.report_progress(f"Running query {state.sql_attempts} (max {max_query_attempts})")
        try:
            result = self._execute_athena_tool(tool, published, invocation)
        except ValueError as error:
            state.last_failure = f"The generated SQL was rejected. {error}"
            self.logger.warning(
                "Rejected generated Athena SQL (request_id=%s): %.300s",
                invocation.request_id,
                error,
            )
            invocation.report_progress(f"{query} was rejected")
            return {"error": str(error)}

        if isinstance(result, QueryFailure):
            state.last_failure = self._query_failure(result, invocation)
            invocation.report_progress(f"{query} failed")
        elif result.rows:
            state.evidence[result.query_id] = result
            invocation.report_progress(f"{query} returned {_row_count(result)}")
        else:
            state.found_no_rows = True
            invocation.report_progress(f"{query} found nothing")
        return result.as_tool_output()

    def _run_research(
        self,
        conversation: Conversation,
        published: Mapping[str, Partitions],
        settings: LiveSettings,
        invocation: Invocation,
    ) -> tuple[str, str]:
        state = _ResearchState()
        revising_answer = False
        for turn_index in range(settings.max_model_turns):
            invocation.require_to_go_on()
            last_model_turn = turn_index == settings.max_model_turns - 1
            if last_model_turn:
                self._reach_limit(Limit.MODEL_TURNS, invocation)
            final_turn, instruction = self._turn_rules(state, settings, last_model_turn)
            if final_turn and not state.evidence:
                break
            # A turn that revises the answer already has its instruction.
            turn = ask_model(
                conversation,
                invocation,
                None if revising_answer else instruction,
                turn_number=turn_index + 1,
                max_turns=settings.max_model_turns,
            )
            state.last_stop_reason = turn.stop_reason
            if turn.hit_output_limit:
                return "model_output_limit", _cut_short_answer(turn.text, state)
            if not turn.needs_tools:
                revising_answer = self._take_answer(
                    turn.text, state, conversation, invocation, can_revise=not last_model_turn
                )
                if revising_answer:
                    continue
                break
            revising_answer = False
            if final_turn:
                break
            tool_results = self._execute_tool_calls(
                turn.tool_calls, state, published, settings, invocation
            )
            conversation.add_tool_results(
                tool_results, budget_left=self._budget_left(state, settings)
            )
        return self._research_result(state, invocation)

    def _turn_rules(
        self, state: _ResearchState, settings: LiveSettings, last_model_turn: bool
    ) -> tuple[bool, str | None]:
        """Whether the next turn is the final one, and the instruction for it. The model is told
        of the SQL limit once, since the conversation keeps what it was told."""
        sql_exhausted = state.sql_attempts >= settings.max_query_attempts
        python_available = (
            self.interpreter is not None
            and state.python_sessions < settings.max_python_sessions
            and bool(state.evidence)
        )
        if (sql_exhausted and not python_available) or last_model_turn:
            return True, FINAL_ANSWER
        if sql_exhausted and not state.told_of_sql_limit:
            state.told_of_sql_limit = True
            return False, PYTHON_AFTER_SQL_LIMIT
        return False, None

    def _budget_left(self, state: _ResearchState, settings: LiveSettings) -> str:
        python_sessions_left = (
            None
            if self.interpreter is None
            else settings.max_python_sessions - state.python_sessions
        )
        return budget_left(
            settings.max_query_attempts - state.sql_attempts,
            settings.max_query_attempts,
            python_sessions_left,
            settings.max_python_sessions,
        )

    def _take_answer(
        self,
        text: str,
        state: _ResearchState,
        conversation: Conversation,
        invocation: Invocation,
        *,
        can_revise: bool,
    ) -> bool:
        """Keeps the model's answer, without markup. True when it asks the model to write the
        answer again in Markdown, so the research goes on."""
        if has_markup(text):
            if state.evidence and not state.asked_for_markdown and can_revise:
                state.asked_for_markdown = True
                invocation.record_answer_markup("rewrite_requested")
                invocation.report_progress(
                    "The answer had HTML, SVG or an image, so asking for Markdown"
                )
                conversation.ask_to_revise(text, MARKDOWN_ONLY)
                # In case the next turn brings no answer.
                state.outcome, state.answer = "answered", without_markup(text)
                return True
            invocation.record_answer_markup("removed")
            text = without_markup(text)
        state.outcome = "answered" if text else "no_model_answer"
        state.answer = text or "The model returned no answer."
        return False

    def _research_result(self, state: _ResearchState, invocation: Invocation) -> tuple[str, str]:
        if state.evidence:
            return state.outcome, state.answer
        if state.found_no_rows:
            return "no_data", "No matching rows were found in the published equity research data."
        last_failure = state.last_failure
        if last_failure is None:
            last_failure = "The model did not submit an Athena query."
            self.logger.warning(
                "No Athena query was attempted (request_id=%s, stop_reason=%s)",
                invocation.request_id,
                state.last_stop_reason,
            )
        return "no_evidence", f"I couldn't verify an answer. {last_failure}"

    def _start_conversation(
        self,
        prompt: str,
        invocation: Invocation,
        *,
        model: BedrockModel,
        turns: Sequence[Turn],
        preferences: Sequence[str],
        settings: LiveSettings,
        guidance: Guidance,
    ) -> tuple[Conversation, dict[str, Partitions]]:
        published = self.published_tables.partitions(invocation)
        instructions = equity_research_context(
            self.tables.catalog,
            published,
            tools=self.tools,
            max_rows=MAX_SHOWN_ROWS,
            max_chars=MAX_SHOWN_BYTES,
            max_query_attempts=settings.max_query_attempts,
            max_python_sessions=settings.max_python_sessions,
            guidance=guidance,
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


def _cut_short_answer(text: str, state: _ResearchState) -> str:
    """The answer when the model reached its output limit, with its partial text when there is
    evidence for it."""
    answer = "The model reached its output limit before it could finish the answer."
    if text and state.evidence:
        return f"{answer}\n\n**Partial answer**\n\n{without_markup(text)}"
    if not state.evidence and not state.found_no_rows and state.last_failure:
        return f"{answer} {state.last_failure}"
    return answer


def _row_count(result: QueryRows) -> str:
    count = len(result.rows)
    if result.truncated:
        return f"more than {count} rows"
    return "1 row" if count == 1 else f"{count} rows"
