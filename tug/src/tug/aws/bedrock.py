"""Run model conversations through the AWS Bedrock Converse API."""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from random import uniform
from typing import Any

from botocore.exceptions import ClientError

from ..conversation import Turn, messages
from ..invocation import CallSizes, Invocation, RequestDeadlineExceeded, TokenUsage
from .errors import aws_error_code, aws_error_details
from .pacing import CallPacer

_TOOL_USE = "tool_use"
_BUSY = {"ThrottlingException", "ServiceUnavailableException"}
_LONGEST_WAITS_WHEN_BUSY = (2, 4, 8, 16, 16)
# An inference profile's geography, if any, then the provider: global.amazon.ergo-1.0
_MODEL_ID = re.compile(r"(?:(?:global|us|us-gov|eu|apac|jp|au|ca)\.)?[a-z0-9]+\.(?P<name>.+)")


@dataclass(frozen=True)
class BedrockModel:
    model_id: str
    max_tokens: int = 1600
    temperature: float | None = None
    calls_per_minute: float | None = None
    cache_prompt: bool = False
    reasoning_request_fields: Mapping[str, Any] | None = None

    @property
    def name(self) -> str:
        """The model and its version, such as ergo-1.0 or claude-sonnet-5-5."""
        model_id = _MODEL_ID.fullmatch(self.model_id)
        return model_id["name"] if model_id else self.model_id


class ModelUnavailable(Exception):
    pass


class ModelBusy(ModelUnavailable):
    """Still throttled after Tug's own retries. Callers that don't tell busy apart see it as
    unavailable."""


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ModelTurn:
    stop_reason: str
    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    usage: TokenUsage = field(default_factory=TokenUsage)
    sizes: CallSizes = field(default_factory=CallSizes)

    @property
    def needs_tools(self) -> bool:
        return self.stop_reason == _TOOL_USE

    @property
    def hit_output_limit(self) -> bool:
        return self.stop_reason == "max_tokens"


class Bedrock:
    def __init__(self, client: Any) -> None:
        self._client = client
        self._pacers: dict[str, CallPacer] = {}

    def start_conversation(
        self,
        prompt: str,
        instructions: str,
        tools: Sequence[dict[str, Any]],
        *,
        model: BedrockModel,
        turns: Sequence[Turn] = (),
        beside_prompt: Sequence[str] = (),
    ) -> "Conversation":
        """A conversation that asks the prompt after the turns, with the texts beside the prompt
        in its message."""
        pacer = None
        if model.calls_per_minute is not None:
            # Shared by every conversation with the model, because Bedrock counts them together.
            pacer = self._pacers.setdefault(model.model_id, CallPacer(model.calls_per_minute))
        return Conversation(
            self._client,
            model,
            messages(prompt, turns, beside_prompt),
            instructions,
            tools,
            pacer,
        )


class Conversation:
    def __init__(
        self,
        client: Any,
        model: BedrockModel,
        messages: list[dict[str, Any]],
        instructions: str,
        tools: Sequence[dict[str, Any]],
        pacer: CallPacer | None,
    ) -> None:
        self._client = client
        self._pacer = pacer
        self.model_id = model.model_id
        self.model_name = model.name
        self._inference_config: dict[str, int | float] = {"maxTokens": model.max_tokens}
        if model.temperature is not None:
            self._inference_config["temperature"] = model.temperature
        self._system: list[dict[str, Any]] = [{"text": instructions}]
        if model.cache_prompt:
            # Covers the tool definitions too, which Bedrock reads before the instructions.
            self._system.append({"cachePoint": {"type": "default"}})
        self._tool_config = tool_config(tools) if tools else None
        self._reasoning_request_fields = model.reasoning_request_fields
        self._messages = messages
        self._new_input_chars = sum(_content_chars(message) for message in messages)

    def next_turn(self, invocation: Invocation, *, instruction: str | None = None) -> ModelTurn:
        messages = self._messages.copy()
        if instruction is not None:
            # This user message has yet to be sent. Keep the signed prefix intact.
            messages[-1] = {
                "role": "user",
                "content": [*messages[-1]["content"], {"text": instruction}],
            }
        try:
            response = self._converse(messages, invocation)
        except ClientError as error:
            code = aws_error_code(error)
            if code in {"AccessDeniedException", "ResourceNotFoundException"}:
                raise ModelUnavailable(aws_error_details(error)) from error
            if code in _BUSY:
                raise ModelBusy(aws_error_details(error)) from error
            raise
        stop_reason = response["stopReason"]
        usage = _token_usage(response.get("usage", {}))
        message = response["output"]["message"]
        sizes = _call_sizes(
            new_input=self._new_input_chars + len(instruction or ""), reply=message["content"]
        )
        self._new_input_chars = 0
        if instruction is not None:
            # Replay the messages as sent, so the next call starts the same and reads them from
            # the cache.
            self._messages[-1] = messages[-1]
        if stop_reason == _TOOL_USE:
            # Replay the full message, including any signed reasoning blocks.
            self._messages.append(message)
            calls = []
            for block in message["content"]:
                if "toolUse" in block:
                    tool = block["toolUse"]
                    arguments = tool.get("input")
                    calls.append(
                        ToolCall(
                            tool["toolUseId"],
                            tool["name"],
                            arguments if isinstance(arguments, dict) else {},
                        )
                    )
            return ModelTurn(stop_reason, tool_calls=tuple(calls), usage=usage, sizes=sizes)
        text = "\n".join(block["text"] for block in message["content"] if "text" in block)
        return ModelTurn(stop_reason, text=text, usage=usage, sizes=sizes)

    def _converse(self, messages: list[dict[str, Any]], invocation: Invocation) -> dict[str, Any]:
        waits = iter(_LONGEST_WAITS_WHEN_BUSY)
        while True:
            self._wait_for_turn(invocation)
            try:
                request: dict[str, Any] = {
                    "modelId": self.model_id,
                    "system": self._system,
                    "messages": messages,
                    "inferenceConfig": self._inference_config,
                }
                if self._tool_config:
                    request["toolConfig"] = self._tool_config
                if self._reasoning_request_fields:
                    request["additionalModelRequestFields"] = self._reasoning_request_fields
                response: dict[str, Any] = self._client.converse(**request)
                return response
            except ClientError as error:
                longest = next(waits, None)
                if aws_error_code(error) not in _BUSY or longest is None:
                    raise
                # Random, so that requests throttled together do not all return together.
                wait = uniform(longest / 2, longest)
                if wait >= invocation.seconds_left():
                    raise
                invocation.report_progress(f"The model is busy. Trying again in {wait:.0f} s")
                invocation.pause(wait)

    def _wait_for_turn(self, invocation: Invocation) -> None:
        wait = self._pacer.reserve() if self._pacer else 0
        if wait >= invocation.seconds_left():
            raise RequestDeadlineExceeded
        if wait >= 1:
            invocation.report_progress(f"Pausing {wait:.0f} s before asking the model")
        if wait:
            invocation.pause(wait)

    def ask_to_revise(self, answer: str, instruction: str) -> None:
        """Replies to the answer of the last turn, so that the next turn revises it."""
        self._messages.append({"role": "assistant", "content": [{"text": answer}]})
        self._messages.append({"role": "user", "content": [{"text": instruction}]})
        self._new_input_chars += len(instruction)

    def add_tool_results(
        self, results: Sequence[tuple[str, dict[str, Any]]], *, budget_left: str
    ) -> None:
        message = {
            "role": "user",
            "content": [
                *(tool_result(call_id, result) for call_id, result in results),
                {"text": budget_left},
            ],
        }
        self._messages.append(message)
        self._new_input_chars += _content_chars(message)


def _token_usage(usage: Mapping[str, int]) -> TokenUsage:
    return TokenUsage(
        input=usage.get("inputTokens", 0),
        output=usage.get("outputTokens", 0),
        cache_read=usage.get("cacheReadInputTokens", 0),
        cache_write=usage.get("cacheWriteInputTokens", 0),
    )


def _content_chars(message: Mapping[str, Any]) -> int:
    """The characters of a message's texts and tool results, as JSON for the results."""
    return sum(
        len(block["text"])
        if "text" in block
        else len(json.dumps(block["toolResult"]["content"], default=str))
        for block in message["content"]
        if "text" in block or "toolResult" in block
    )


def _call_sizes(*, new_input: int, reply: Sequence[Mapping[str, Any]]) -> CallSizes:
    reasoning = redacted_reasoning_bytes = text = tool_input = 0
    for block in reply:
        if "reasoningContent" in block:
            reasoning += len(block["reasoningContent"].get("reasoningText", {}).get("text", ""))
            redacted_reasoning_bytes += len(block["reasoningContent"].get("redactedContent", b""))
        elif "text" in block:
            text += len(block["text"])
        elif "toolUse" in block:
            tool_input += len(json.dumps(block["toolUse"].get("input", {}), default=str))
    return CallSizes(
        new_input=new_input,
        reasoning=reasoning,
        redacted_reasoning_bytes=redacted_reasoning_bytes,
        text=text,
        tool_input=tool_input,
    )


def tool_config(tools: Sequence[dict[str, Any]]) -> dict[str, Any]:
    return {
        "tools": [
            {
                "toolSpec": {
                    "name": tool["name"],
                    "description": tool["description"],
                    "inputSchema": {"json": tool["inputSchema"]},
                }
            }
            for tool in tools
        ]
    }


def tool_result(tool_use_id: str, result: dict[str, Any]) -> dict[str, Any]:
    return {"toolResult": {"toolUseId": tool_use_id, "content": [{"json": result}]}}
