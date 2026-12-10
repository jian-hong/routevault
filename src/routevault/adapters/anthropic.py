"""Anthropic Messages API adapter normalized to OpenAI chat completion schema."""

from __future__ import annotations

import time
import uuid
from typing import Any

import httpx

from routevault.adapters.base import ProviderAdapter, classify_http_status
from routevault.exceptions import ErrorClass, UpstreamProviderError
from routevault.models import (
    ChatCompletionChoice,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChoiceMessage,
    UsageStats,
)
from routevault.vault import SecretKey

ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_ANTHROPIC_MAX_TOKENS = 1024

STOP_REASON_MAP: dict[str, str] = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
}


class AnthropicAdapter(ProviderAdapter):
    """Translates OpenAI chat completion payloads to Anthropic /v1/messages and back."""

    provider_name = "anthropic"

    def __init__(self, default_base_url: str = "https://api.anthropic.com/v1") -> None:
        self.default_base_url = default_base_url.rstrip("/")

    def endpoint_url(self, base_url: str | None = None) -> str:
        root = (base_url or self.default_base_url).rstrip("/")
        return f"{root}/messages"

    async def complete(
        self,
        client: httpx.AsyncClient,
        request: ChatCompletionRequest,
        model: str,
        api_key: SecretKey | None,
        timeout_seconds: float,
        base_url: str | None = None,
        left_machine: bool = True,
    ) -> ChatCompletionResponse:
        if api_key is None:
            raise UpstreamProviderError(
                provider=self.provider_name,
                model=model,
                error_class=ErrorClass.AUTH_ERROR,
                message="Missing API key for Anthropic provider",
                left_machine=False,
            )

        system_parts: list[str] = []
        convo_messages: list[dict[str, str]] = []
        for msg in request.messages:
            if msg.role in {"system", "developer"}:
                if msg.content:
                    system_parts.append(msg.content)
            elif msg.role == "assistant":
                convo_messages.append({"role": "assistant", "content": msg.content})
            else:
                convo_messages.append({"role": "user", "content": msg.content})

        if not convo_messages:
            raise UpstreamProviderError(
                provider=self.provider_name,
                model=model,
                error_class=ErrorClass.INVALID_REQUEST,
                message="Anthropic Messages API requires at least one non-system message",
                status_code=400,
                left_machine=False,
            )

        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": request.max_tokens or DEFAULT_ANTHROPIC_MAX_TOKENS,
            "messages": convo_messages,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        if request.temperature is not None:
            payload["temperature"] = min(1.0, request.temperature)
        if request.top_p is not None:
            payload["top_p"] = request.top_p
        if request.stop is not None:
            payload["stop_sequences"] = (
                [request.stop] if isinstance(request.stop, str) else list(request.stop)
            )

        headers = {
            "x-api-key": api_key.reveal(),
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }
        url = self.endpoint_url(base_url)

        try:
            resp = await client.post(
                url,
                json=payload,
                headers=headers,
                timeout=timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise UpstreamProviderError(
                provider=self.provider_name,
                model=model,
                error_class=ErrorClass.TIMEOUT,
                message=f"Timed out after {timeout_seconds:.1f}s",
                left_machine=left_machine,
            ) from exc
        except httpx.RequestError as exc:
            raise UpstreamProviderError(
                provider=self.provider_name,
                model=model,
                error_class=ErrorClass.NETWORK_ERROR,
                message=f"Network transport error: {exc}",
                left_machine=left_machine,
            ) from exc

        if resp.status_code >= 400:
            err_class = classify_http_status(resp.status_code)
            detail = _extract_anthropic_error(resp)
            raise UpstreamProviderError(
                provider=self.provider_name,
                model=model,
                error_class=err_class,
                message=f"HTTP {resp.status_code}: {detail}",
                status_code=resp.status_code,
                left_machine=left_machine,
            )

        try:
            body = resp.json()
        except ValueError as exc:
            raise UpstreamProviderError(
                provider=self.provider_name,
                model=model,
                error_class=ErrorClass.SERVER_ERROR,
                message="Anthropic returned invalid JSON",
                status_code=resp.status_code,
                left_machine=left_machine,
            ) from exc

        return _parse_anthropic_response(body, fallback_model=model)


def _extract_anthropic_error(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict) and isinstance(err.get("message"), str):
                return str(err["message"])
    except ValueError:
        pass
    return resp.text[:240] or "unknown anthropic error"


def _parse_anthropic_response(body: dict[str, Any], fallback_model: str) -> ChatCompletionResponse:
    content_blocks = body.get("content")
    text_parts: list[str] = []
    if isinstance(content_blocks, list):
        for block in content_blocks:
            if isinstance(block, dict) and block.get("type") == "text":
                text_val = block.get("text")
                if isinstance(text_val, str):
                    text_parts.append(text_val)

    stop_reason_raw = str(body.get("stop_reason") or "end_turn")
    finish_reason = STOP_REASON_MAP.get(stop_reason_raw, "stop")

    raw_usage = body.get("usage")
    if isinstance(raw_usage, dict):
        prompt_tokens = max(0, int(raw_usage.get("input_tokens", 0)))
        completion_tokens = max(0, int(raw_usage.get("output_tokens", 0)))
    else:
        prompt_tokens = 0
        completion_tokens = 0

    msg_id = str(body.get("id") or f"msg_{uuid.uuid4().hex[:20]}")
    return ChatCompletionResponse(
        id=msg_id,
        created=int(time.time()),
        model=str(body.get("model") or fallback_model),
        choices=[
            ChatCompletionChoice(
                index=0,
                message=ChoiceMessage(content="".join(text_parts)),
                finish_reason=finish_reason,
            )
        ],
        usage=UsageStats(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        ),
    )
