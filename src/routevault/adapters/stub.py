"""Offline deterministic stub adapter that never leaves the machine."""

from __future__ import annotations

import hashlib
import math
import time

import httpx

from routevault.adapters.base import ProviderAdapter
from routevault.models import (
    ChatCompletionChoice,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChoiceMessage,
    UsageStats,
)
from routevault.vault import SecretKey


class StubAdapter(ProviderAdapter):
    """In-process stub adapter for offline demos, tests, and local verification."""

    requires_api_key = False

    def __init__(self, provider_name: str = "local") -> None:
        self.provider_name = provider_name
        self.default_base_url = "http://127.0.0.1:0/stub"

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
        left_machine: bool = False,
    ) -> ChatCompletionResponse:
        del client, api_key, timeout_seconds, base_url, left_machine
        last_user = next(
            (m.content for m in reversed(request.messages) if m.role == "user"),
            request.messages[-1].content,
        )
        digest = hashlib.sha256(f"{self.provider_name}:{model}:{last_user}".encode()).hexdigest()
        reply = f"[stub:{self.provider_name}/{model}] Processed locally: {last_user[:120]}"

        total_chars = sum(len(m.content) for m in request.messages)
        prompt_tokens = max(8, math.ceil(total_chars / 4) + 6 * len(request.messages))
        completion_tokens = min(request.max_tokens or 64, max(16, math.ceil(len(reply) / 3)))

        return ChatCompletionResponse(
            id=f"chatcmpl-stub-{digest[:16]}",
            created=int(time.time()),
            model=model,
            choices=[
                ChatCompletionChoice(
                    index=0,
                    message=ChoiceMessage(content=reply),
                    finish_reason="stop",
                )
            ],
            usage=UsageStats(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
            ),
        )
