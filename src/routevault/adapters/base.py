"""Base adapter interface and HTTP error classification utilities."""

from __future__ import annotations

from abc import ABC, abstractmethod

import httpx

from routevault.exceptions import ErrorClass
from routevault.models import ChatCompletionRequest, ChatCompletionResponse
from routevault.vault import SecretKey


def classify_http_status(status_code: int) -> ErrorClass:
    """Map an upstream HTTP response code to a normalized ErrorClass."""
    if status_code == 429:
        return ErrorClass.RATE_LIMIT
    if status_code in {401, 403}:
        return ErrorClass.AUTH_ERROR
    if status_code == 408:
        return ErrorClass.TIMEOUT
    if status_code >= 500:
        return ErrorClass.SERVER_ERROR
    return ErrorClass.INVALID_REQUEST


class ProviderAdapter(ABC):
    """Abstract adapter translating OpenAI-compatible requests to a provider API."""

    provider_name: str
    default_base_url: str
    requires_api_key: bool = True

    @abstractmethod
    def endpoint_url(self, base_url: str | None = None) -> str:
        """Return the full target URL for chat completions on this provider."""

    @abstractmethod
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
        """Execute a chat completion call and normalize the response."""
