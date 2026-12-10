"""OpenAI and Groq (OpenAI-compatible) provider adapters."""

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


class OpenAICompatibleAdapter(ProviderAdapter):
    """Adapter for providers implementing the OpenAI /chat/completions wire protocol."""

    def __init__(self, provider_name: str, default_base_url: str) -> None:
        self.provider_name = provider_name
        self.default_base_url = default_base_url.rstrip("/")

    def endpoint_url(self, base_url: str | None = None) -> str:
        root = (base_url or self.default_base_url).rstrip("/")
        return f"{root}/chat/completions"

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
                message="Missing API key for OpenAI-compatible provider",
                left_machine=False,
            )

        url = self.endpoint_url(base_url)
        payload: dict[str, Any] = {
            "model": model,
            "messages": [msg.model_dump(exclude_none=True) for msg in request.messages],
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.top_p is not None:
            payload["top_p"] = request.top_p
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens
        if request.stop is not None:
            payload["stop"] = request.stop
        if request.user is not None:
            payload["user"] = request.user

        headers = {
            "Authorization": f"Bearer {api_key.reveal()}",
            "Content-Type": "application/json",
        }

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
            detail = _extract_error_detail(resp)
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
                message="Upstream returned invalid JSON",
                status_code=resp.status_code,
                left_machine=left_machine,
            ) from exc

        return _parse_openai_response(body, fallback_model=model)


class OpenAIAdapter(OpenAICompatibleAdapter):
    """Adapter for OpenAI's official API."""

    def __init__(self, default_base_url: str = "https://api.openai.com/v1") -> None:
        super().__init__(provider_name="openai", default_base_url=default_base_url)


class GroqAdapter(OpenAICompatibleAdapter):
    """Adapter for Groq's OpenAI-compatible inference API."""

    def __init__(self, default_base_url: str = "https://api.groq.com/openai/v1") -> None:
        super().__init__(provider_name="groq", default_base_url=default_base_url)


def _extract_error_detail(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict) and isinstance(err.get("message"), str):
                return str(err["message"])
            if isinstance(err, str):
                return err
    except ValueError:
        pass
    return resp.text[:240] or "unknown upstream error"


def _parse_openai_response(body: dict[str, Any], fallback_model: str) -> ChatCompletionResponse:
    raw_choices = body.get("choices")
    choices: list[ChatCompletionChoice] = []
    if isinstance(raw_choices, list) and raw_choices:
        for idx, item in enumerate(raw_choices):
            if not isinstance(item, dict):
                continue
            msg = item.get("message")
            content = ""
            if isinstance(msg, dict) and isinstance(msg.get("content"), str):
                content = msg["content"]
            finish_reason = item.get("finish_reason")
            choices.append(
                ChatCompletionChoice(
                    index=int(item.get("index", idx)),
                    message=ChoiceMessage(content=content),
                    finish_reason=str(finish_reason) if finish_reason is not None else "stop",
                )
            )
    if not choices:
        choices = [
            ChatCompletionChoice(
                index=0,
                message=ChoiceMessage(content=""),
                finish_reason="stop",
            )
        ]

    raw_usage = body.get("usage")
    if isinstance(raw_usage, dict):
        prompt_tokens = max(0, int(raw_usage.get("prompt_tokens", 0)))
        completion_tokens = max(0, int(raw_usage.get("completion_tokens", 0)))
        total_tokens = max(
            prompt_tokens + completion_tokens,
            int(raw_usage.get("total_tokens", prompt_tokens + completion_tokens)),
        )
    else:
        prompt_tokens = 0
        completion_tokens = 0
        total_tokens = 0

    return ChatCompletionResponse(
        id=str(body.get("id") or f"chatcmpl-{uuid.uuid4().hex[:24]}"),
        created=int(body.get("created") or int(time.time())),
        model=str(body.get("model") or fallback_model),
        choices=choices,
        usage=UsageStats(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        ),
    )
