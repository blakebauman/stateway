"""Streaming adapter for OpenAI-compatible chat completion gateways."""

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import httpx
from pydantic import BaseModel, ConfigDict, Field, JsonValue, SecretStr

from .messages import (
    AssistantMessage,
    ChatRequest,
    Message,
    ModelEvent,
    ResponseEnd,
    TextDelta,
    ToolCall,
    ToolMessage,
    Usage,
)
from .providers import ProviderError

__all__ = ["OpenAICompatibleConfig", "OpenAICompatibleProvider"]

_RETRYABLE = frozenset({408, 409, 429, 500, 502, 503, 504})
_MAX_LINE = 1 << 20


class OpenAICompatibleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    base_url: str = "https://api.openai.com/v1"
    api_key: SecretStr | None = None
    timeout_seconds: float = Field(default=120, gt=0)
    max_retries: int = Field(default=2, ge=0, le=5)
    retry_base_seconds: float = Field(default=0.5, ge=0)


def _wire_message(message: Message) -> dict[str, JsonValue]:
    match message:
        case AssistantMessage(tool_calls=calls) if calls:
            return {
                "role": "assistant",
                "content": message.content or None,
                "tool_calls": [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
                    }
                    for call in calls
                ],
            }
        case ToolMessage():
            return {
                "role": "tool",
                "tool_call_id": message.tool_call_id,
                "content": message.content,
            }
        case _:
            return {"role": message.role, "content": message.content}


@dataclass
class _PartialCall:
    id: str = ""
    name: str = ""
    arguments: list[str] = field(default_factory=list)


class OpenAICompatibleProvider:
    """Calls ``POST {base_url}/chat/completions`` with ``stream: true``.

    Retries happen only before the first event is read, so a retry can never duplicate
    output that a caller has already seen.
    """

    def __init__(
        self, config: OpenAICompatibleConfig, *, client: httpx.AsyncClient | None = None
    ) -> None:
        self._config = config
        self._client = client if client is not None else httpx.AsyncClient()
        self._owns_client = client is None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _payload(self, request: ChatRequest) -> dict[str, JsonValue]:
        payload: dict[str, JsonValue] = {
            "model": request.model,
            "stream": True,
            "stream_options": {"include_usage": True},
            "messages": [_wire_message(message) for message in request.messages],
        }
        if request.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters,
                    },
                }
                for tool in request.tools
            ]
        return payload

    async def stream(self, request: ChatRequest) -> AsyncIterator[ModelEvent]:
        headers = {"accept": "text/event-stream"}
        if self._config.api_key is not None:
            headers["authorization"] = f"Bearer {self._config.api_key.get_secret_value()}"
        url = self._config.base_url.rstrip("/") + "/chat/completions"
        payload = self._payload(request)
        for attempt in range(self._config.max_retries + 1):
            http_request = self._client.build_request(
                "POST", url, json=payload, headers=headers, timeout=self._config.timeout_seconds
            )
            try:
                response = await self._client.send(http_request, stream=True)
            except httpx.TransportError as error:
                if attempt == self._config.max_retries:
                    raise ProviderError(
                        f"Gateway connection failed ({type(error).__name__})"
                    ) from None
                await asyncio.sleep(self._config.retry_base_seconds * 2**attempt)
                continue
            if response.status_code in _RETRYABLE and attempt < self._config.max_retries:
                await response.aclose()
                await asyncio.sleep(self._config.retry_base_seconds * 2**attempt)
                continue
            try:
                if response.status_code >= 400:
                    raise ProviderError(
                        f"Gateway returned HTTP {response.status_code}",
                        status=response.status_code,
                    )
                async for event in self._events(response):
                    yield event
                return
            finally:
                await response.aclose()

    async def _events(self, response: httpx.Response) -> AsyncIterator[ModelEvent]:
        text: list[str] = []
        calls: dict[int, _PartialCall] = {}
        usage = Usage()
        finish = "stop"
        async for line in response.aiter_lines():
            if len(line) > _MAX_LINE:
                raise ProviderError("Gateway sent an oversized stream line")
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                raise ProviderError("Gateway sent malformed stream data") from None
            if isinstance(chunk.get("usage"), dict):
                usage = Usage(
                    input_tokens=int(chunk["usage"].get("prompt_tokens") or 0),
                    output_tokens=int(chunk["usage"].get("completion_tokens") or 0),
                )
            for choice in chunk.get("choices") or ():
                delta = choice.get("delta") or {}
                if content := delta.get("content"):
                    text.append(content)
                    yield TextDelta(text=content)
                for piece in delta.get("tool_calls") or ():
                    partial = calls.setdefault(int(piece.get("index", 0)), _PartialCall())
                    partial.id = piece.get("id") or partial.id
                    function = piece.get("function") or {}
                    partial.name = function.get("name") or partial.name
                    if arguments := function.get("arguments"):
                        partial.arguments.append(arguments)
                if choice.get("finish_reason"):
                    finish = str(choice["finish_reason"])
        tool_calls: list[ToolCall] = []
        for index in sorted(calls):
            partial = calls[index]
            raw = "".join(partial.arguments) or "{}"
            try:
                arguments = json.loads(raw)
            except json.JSONDecodeError:
                arguments = {"_unparsed": raw[:2000]}
            if not isinstance(arguments, dict):
                arguments = {"_unparsed": raw[:2000]}
            tool_calls.append(
                ToolCall(id=partial.id or f"call_{index}", name=partial.name, arguments=arguments)
            )
        yield ResponseEnd(
            message=AssistantMessage(content="".join(text), tool_calls=tuple(tool_calls)),
            usage=usage,
            finish_reason=finish,
        )
