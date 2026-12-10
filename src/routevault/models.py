"""Pydantic v2 models for OpenAI-compatible chat completions, routing, budgets, and auditing."""

from __future__ import annotations

import time
import uuid
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ChatMessage(BaseModel):
    """A single message in an OpenAI-compatible chat conversation."""

    model_config = ConfigDict(extra="allow")

    role: Literal["system", "developer", "user", "assistant", "tool"]
    content: str
    name: str | None = None


class ChatCompletionRequest(BaseModel):
    """OpenAI-compatible POST /v1/chat/completions payload."""

    model_config = ConfigDict(extra="allow")

    model: str = Field(min_length=1)
    messages: list[ChatMessage] = Field(min_length=1)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    top_p: float | None = Field(default=None, ge=0.0, le=1.0)
    max_tokens: int | None = Field(default=None, ge=1)
    stop: str | list[str] | None = None
    stream: bool = False
    user: str | None = None


class ChoiceMessage(BaseModel):
    """Assistant message inside a completion choice."""

    role: Literal["assistant"] = "assistant"
    content: str


class ChatCompletionChoice(BaseModel):
    """Single completion candidate."""

    index: int = 0
    message: ChoiceMessage
    finish_reason: str | None = "stop"


class UsageStats(BaseModel):
    """Token usage statistics for a chat completion."""

    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)


class ChatCompletionResponse(BaseModel):
    """OpenAI-compatible chat completion response."""

    id: str = Field(default_factory=lambda: f"chatcmpl-{uuid.uuid4().hex[:24]}")
    object: Literal["chat.completion"] = "chat.completion"
    created: int = Field(default_factory=lambda: int(time.time()))
    model: str
    choices: list[ChatCompletionChoice]
    usage: UsageStats


class BudgetStatus(StrEnum):
    """Result state of a budget check."""

    OK = "ok"
    SOFT_STOP = "soft_stop"
    HARD_STOP = "hard_stop"


class BudgetRule(BaseModel):
    """Spend cap configuration scoped to a provider and/or model."""

    scope_provider: str = "*"
    scope_model: str = "*"
    daily_cap_usd: float | None = Field(default=None, gt=0.0)
    monthly_cap_usd: float | None = Field(default=None, gt=0.0)
    soft_ratio: float = Field(default=0.8, gt=0.0, le=1.0)
    fallback_model: str | None = None


class BudgetCheckResult(BaseModel):
    """Outcome of checking spend caps before dispatching a request."""

    status: BudgetStatus = BudgetStatus.OK
    daily_spend_usd: float = 0.0
    monthly_spend_usd: float = 0.0
    matched_provider: str | None = None
    matched_model: str | None = None
    triggered_period: str | None = None
    cap_usd: float | None = None
    fallback_model: str | None = None


class AuditRecord(BaseModel):
    """Persistent audit log entry recorded for every handled request."""

    id: int | None = None
    timestamp: str
    request_id: str
    requested_model: str
    resolved_provider: str
    resolved_model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    left_machine: bool = False
    status: str
    failover_attempts: int = 0
    detail: str | None = None


class ProviderTarget(BaseModel):
    """One candidate provider/model endpoint in an ordered routing chain."""

    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    timeout_seconds: float = Field(default=15.0, gt=0.0)
    base_url: str | None = None

    @classmethod
    def parse(cls, spec: str, default_timeout: float = 15.0) -> ProviderTarget:
        """Parse 'provider/model' specification into a ProviderTarget."""
        cleaned = spec.strip()
        if "/" not in cleaned:
            raise ValueError(f"Expected 'provider/model' target format, got '{spec}'")
        provider, model = cleaned.split("/", 1)
        provider = provider.strip().lower()
        model = model.strip()
        if not provider or not model:
            raise ValueError(f"Invalid target specification '{spec}'")
        return cls(provider=provider, model=model, timeout_seconds=default_timeout)


class RouteDispatchResult(BaseModel):
    """Full result returned by the router including telemetry metadata."""

    response: ChatCompletionResponse
    provider: str
    resolved_model: str
    cost_usd: float
    left_machine: bool
    failover_attempts: int
    budget_status: BudgetStatus
    cutover_applied: bool = False


class DryRunHop(BaseModel):
    """One hop in a failover chain evaluated without network or key decryption."""

    hop_index: int
    provider: str
    model: str
    endpoint_url: str
    budget_status: BudgetStatus
    estimated_cost_usd: float
    gate_allowed: bool
    left_machine: bool
    key_available: bool | None = None
    gate_reason: str | None = None
    ready: bool = False


class DryRunReport(BaseModel):
    """Offline inspection report for a chat completion request."""

    object: Literal["routevault.dry_run"] = "routevault.dry_run"
    requested_model: str
    selected_provider: str | None = None
    selected_model: str | None = None
    cutover_applied: bool = False
    budget_status: BudgetStatus = BudgetStatus.OK
    would_hard_stop: bool = False
    would_leave_machine: bool = False
    estimated_cost_usd: float = 0.0
    hops: list[DryRunHop] = Field(default_factory=list)
    detail: str | None = None
