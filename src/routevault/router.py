"""Routing table, error-class failover, budget cutover/hard-stop, and audit orchestration."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx

from routevault.adapters import (
    AnthropicAdapter,
    GroqAdapter,
    OpenAIAdapter,
    ProviderAdapter,
    StubAdapter,
)
from routevault.exceptions import (
    BudgetHardStopError,
    ErrorClass,
    GateDeniedError,
    KeyNotFoundError,
    RouteExhaustedError,
    UpstreamProviderError,
)
from routevault.gate import EgressGate
from routevault.ledger import SpendLedger
from routevault.models import (
    AuditRecord,
    BudgetStatus,
    ChatCompletionRequest,
    ProviderTarget,
    RouteDispatchResult,
)
from routevault.pricing import CostEstimator
from routevault.vault import KeyVault

DEFAULT_RETRYABLE_CLASSES: frozenset[ErrorClass] = frozenset(
    {
        ErrorClass.TIMEOUT,
        ErrorClass.NETWORK_ERROR,
        ErrorClass.RATE_LIMIT,
        ErrorClass.SERVER_ERROR,
    }
)


def infer_provider_for_model(model: str) -> str:
    """Infer default provider name from a bare model identifier."""
    lower = model.strip().lower()
    if lower.startswith(("claude-",)):
        return "anthropic"
    if lower.startswith(("llama-", "mixtral-", "gemma")):
        return "groq"
    if lower == "stub":
        return "local"
    return "openai"


def parse_model_or_target(spec: str, default_timeout: float = 15.0) -> ProviderTarget:
    """Parse 'provider/model' or bare 'model' into a ProviderTarget."""
    cleaned = spec.strip()
    if "/" in cleaned:
        return ProviderTarget.parse(cleaned, default_timeout=default_timeout)
    provider = infer_provider_for_model(cleaned)
    return ProviderTarget(provider=provider, model=cleaned, timeout_seconds=default_timeout)


@dataclass(slots=True)
class FailoverPolicy:
    """Controls which upstream error classes trigger failover to the next target."""

    retryable_classes: frozenset[ErrorClass] = DEFAULT_RETRYABLE_CLASSES


@dataclass(slots=True)
class RoutingTable:
    """Maps requested model names or aliases to ordered failover target lists."""

    routes: dict[str, list[ProviderTarget]] = field(default_factory=dict)
    default_timeout_seconds: float = 15.0

    def register(self, model_or_alias: str, targets: list[ProviderTarget]) -> None:
        if not targets:
            raise ValueError("Route target list must not be empty")
        self.routes[model_or_alias.strip().lower()] = list(targets)

    def resolve(self, requested_model: str) -> list[ProviderTarget]:
        """Resolve a requested model name into a deduplicated ordered failover chain."""
        key = requested_model.strip().lower()
        if not key:
            raise ValueError("Requested model must not be empty")

        if key in self.routes:
            return list(self.routes[key])

        if key in {"default", "auto"} and "*" in self.routes:
            return list(self.routes["*"])

        primary = parse_model_or_target(
            requested_model, default_timeout=self.default_timeout_seconds
        )
        chain: list[ProviderTarget] = [primary]

        wildcard = self.routes.get("*") or self.routes.get("default") or []
        seen = {(primary.provider, primary.model.lower())}
        for fallback in wildcard:
            pair = (fallback.provider, fallback.model.lower())
            if pair not in seen:
                seen.add(pair)
                chain.append(fallback)
        return chain


class RouteVaultRouter:
    """Executes chat completion requests across adapters with gate, budget, and failover."""

    def __init__(
        self,
        routing_table: RoutingTable,
        vault: KeyVault,
        gate: EgressGate,
        ledger: SpendLedger,
        estimator: CostEstimator | None = None,
        passphrase: str | None = None,
        failover_policy: FailoverPolicy | None = None,
        adapters: dict[str, ProviderAdapter] | None = None,
        http_client: httpx.AsyncClient | None = None,
        stub_mode: bool = False,
        now_fn: type[datetime] | None = None,
    ) -> None:
        del now_fn
        self.routing_table = routing_table
        self.vault = vault
        self.gate = gate
        self.ledger = ledger
        self.estimator = estimator or CostEstimator()
        self.passphrase = passphrase or ""
        self.failover_policy = failover_policy or FailoverPolicy()
        self.adapters: dict[str, ProviderAdapter] = adapters or {
            "openai": OpenAIAdapter(),
            "anthropic": AnthropicAdapter(),
            "groq": GroqAdapter(),
            "local": StubAdapter(provider_name="local"),
        }
        self._external_client = http_client
        self.stub_mode = stub_mode

    async def dispatch(
        self,
        request: ChatCompletionRequest,
        now: datetime | None = None,
    ) -> RouteDispatchResult:
        """Route a chat completion request through budget checks, gate checks, and failover."""
        request_id = f"rv-{uuid.uuid4().hex[:16]}"
        timestamp_iso = (now or datetime.now(UTC)).astimezone(UTC).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ"
        )

        if request.stream:
            err = UpstreamProviderError(
                provider="router",
                model=request.model,
                error_class=ErrorClass.INVALID_REQUEST,
                message="Streaming responses are not enabled in MVP; set stream=false",
                status_code=400,
                left_machine=False,
            )
            self.ledger.record_audit(
                AuditRecord(
                    timestamp=timestamp_iso,
                    request_id=request_id,
                    requested_model=request.model,
                    resolved_provider="router",
                    resolved_model=request.model,
                    left_machine=False,
                    status="invalid_request",
                    detail=str(err),
                )
            )
            raise err

        targets = self.routing_table.resolve(request.model)
        attempt_errors: list[Exception] = []
        failover_attempts = 0
        any_left_machine = False

        if self._external_client is not None:
            return await self._dispatch_with_client(
                client=self._external_client,
                request=request,
                request_id=request_id,
                timestamp_iso=timestamp_iso,
                targets=targets,
                attempt_errors=attempt_errors,
                failover_attempts=failover_attempts,
                any_left_machine=any_left_machine,
                now=now,
            )

        async with httpx.AsyncClient() as managed_client:
            return await self._dispatch_with_client(
                client=managed_client,
                request=request,
                request_id=request_id,
                timestamp_iso=timestamp_iso,
                targets=targets,
                attempt_errors=attempt_errors,
                failover_attempts=failover_attempts,
                any_left_machine=any_left_machine,
                now=now,
            )

    async def _dispatch_with_client(
        self,
        client: httpx.AsyncClient,
        request: ChatCompletionRequest,
        request_id: str,
        timestamp_iso: str,
        targets: list[ProviderTarget],
        attempt_errors: list[Exception],
        failover_attempts: int,
        any_left_machine: bool,
        now: datetime | None,
    ) -> RouteDispatchResult:
        total_targets = len(targets)

        for idx, candidate in enumerate(targets):
            target = candidate
            cutover_applied = False
            initial_check = self.ledger.check_budget(
                provider=target.provider,
                model=target.model,
                estimated_cost_usd=0.0,
                now=now,
            )

            if (
                initial_check.status == BudgetStatus.SOFT_STOP
                and initial_check.fallback_model
            ):
                fallback_target = parse_model_or_target(
                    initial_check.fallback_model,
                    default_timeout=target.timeout_seconds,
                )
                if (fallback_target.provider, fallback_target.model.lower()) != (
                    target.provider,
                    target.model.lower(),
                ):
                    fb_pre_cost = self.estimator.estimate_pre_call_cost(
                        provider=fallback_target.provider,
                        model=fallback_target.model,
                        messages=request.messages,
                        max_tokens=request.max_tokens,
                    )
                    fb_check = self.ledger.check_budget(
                        provider=fallback_target.provider,
                        model=fallback_target.model,
                        estimated_cost_usd=fb_pre_cost,
                        now=now,
                    )
                    if fb_check.status != BudgetStatus.HARD_STOP:
                        target = fallback_target
                        cutover_applied = True

            pre_cost = self.estimator.estimate_pre_call_cost(
                provider=target.provider,
                model=target.model,
                messages=request.messages,
                max_tokens=request.max_tokens,
            )
            budget_check = self.ledger.check_budget(
                provider=target.provider,
                model=target.model,
                estimated_cost_usd=pre_cost,
                now=now,
            )

            if budget_check.status == BudgetStatus.HARD_STOP:
                period = budget_check.triggered_period or "daily"
                current_spend = (
                    budget_check.daily_spend_usd
                    if period == "daily"
                    else budget_check.monthly_spend_usd
                )
                hard_err = BudgetHardStopError(
                    provider=budget_check.matched_provider or target.provider,
                    model=budget_check.matched_model or target.model,
                    period=period,
                    current_spend_usd=current_spend,
                    cap_usd=budget_check.cap_usd or 0.0,
                )
                self.ledger.record_audit(
                    AuditRecord(
                        timestamp=timestamp_iso,
                        request_id=request_id,
                        requested_model=request.model,
                        resolved_provider=target.provider,
                        resolved_model=target.model,
                        left_machine=any_left_machine,
                        status="hard_stopped",
                        failover_attempts=failover_attempts,
                        detail=str(hard_err),
                    )
                )
                raise hard_err

            if self.stub_mode or target.provider == "local":
                adapter: ProviderAdapter = StubAdapter(provider_name=target.provider)
                endpoint_url = adapter.endpoint_url(target.base_url)
                try:
                    egress = self.gate.authorize(target.provider, endpoint_url)
                except GateDeniedError as gate_err:
                    self.ledger.record_audit(
                        AuditRecord(
                            timestamp=timestamp_iso,
                            request_id=request_id,
                            requested_model=request.model,
                            resolved_provider=target.provider,
                            resolved_model=target.model,
                            left_machine=any_left_machine,
                            status="gate_blocked",
                            failover_attempts=failover_attempts,
                            detail=str(gate_err),
                        )
                    )
                    raise
                secret_key = None
            else:
                maybe_adapter = self.adapters.get(target.provider)
                if maybe_adapter is None:
                    raise ValueError(f"Unsupported provider '{target.provider}'")
                adapter = maybe_adapter
                endpoint_url = adapter.endpoint_url(target.base_url)
                try:
                    secret_key, egress = self.gate.authorize_key_release(
                        vault=self.vault,
                        passphrase=self.passphrase,
                        provider=target.provider,
                        endpoint_url=endpoint_url,
                    )
                except GateDeniedError as gate_err:
                    self.ledger.record_audit(
                        AuditRecord(
                            timestamp=timestamp_iso,
                            request_id=request_id,
                            requested_model=request.model,
                            resolved_provider=target.provider,
                            resolved_model=target.model,
                            left_machine=any_left_machine,
                            status="gate_blocked",
                            failover_attempts=failover_attempts,
                            detail=str(gate_err),
                        )
                    )
                    raise
                except KeyNotFoundError as key_err:
                    if idx + 1 < total_targets:
                        attempt_errors.append(key_err)
                        failover_attempts += 1
                        continue
                    self.ledger.record_audit(
                        AuditRecord(
                            timestamp=timestamp_iso,
                            request_id=request_id,
                            requested_model=request.model,
                            resolved_provider=target.provider,
                            resolved_model=target.model,
                            left_machine=any_left_machine,
                            status="missing_key",
                            failover_attempts=failover_attempts,
                            detail=str(key_err),
                        )
                    )
                    raise

            try:
                any_left_machine = any_left_machine or egress.left_machine
                response = await adapter.complete(
                    client=client,
                    request=request,
                    model=target.model,
                    api_key=secret_key,
                    timeout_seconds=target.timeout_seconds,
                    base_url=target.base_url,
                    left_machine=egress.left_machine,
                )
            except UpstreamProviderError as up_err:
                any_left_machine = any_left_machine or up_err.left_machine
                attempt_errors.append(up_err)
                can_failover = (
                    up_err.error_class in self.failover_policy.retryable_classes
                    and (idx + 1 < total_targets)
                )
                if can_failover:
                    failover_attempts += 1
                    continue

                self.ledger.record_audit(
                    AuditRecord(
                        timestamp=timestamp_iso,
                        request_id=request_id,
                        requested_model=request.model,
                        resolved_provider=target.provider,
                        resolved_model=target.model,
                        left_machine=any_left_machine,
                        status="upstream_error",
                        failover_attempts=failover_attempts,
                        detail=str(up_err),
                    )
                )
                if len(attempt_errors) > 1:
                    raise RouteExhaustedError(request.model, attempt_errors) from up_err
                raise

            cost_usd = self.estimator.estimate_usage_cost(
                provider=target.provider,
                model=target.model,
                prompt_tokens=response.usage.prompt_tokens,
                completion_tokens=response.usage.completion_tokens,
            )
            audit_status = "soft_degraded" if cutover_applied else "ok"
            effective_budget_status = (
                BudgetStatus.SOFT_STOP
                if (cutover_applied or budget_check.status == BudgetStatus.SOFT_STOP)
                else BudgetStatus.OK
            )

            self.ledger.record_audit(
                AuditRecord(
                    timestamp=timestamp_iso,
                    request_id=request_id,
                    requested_model=request.model,
                    resolved_provider=target.provider,
                    resolved_model=target.model,
                    prompt_tokens=response.usage.prompt_tokens,
                    completion_tokens=response.usage.completion_tokens,
                    total_tokens=response.usage.total_tokens,
                    cost_usd=cost_usd,
                    left_machine=any_left_machine,
                    status=audit_status,
                    failover_attempts=failover_attempts,
                    detail=(
                        f"soft_cutover_from={candidate.provider}/{candidate.model}"
                        if cutover_applied
                        else None
                    ),
                )
            )

            return RouteDispatchResult(
                response=response,
                provider=target.provider,
                resolved_model=target.model,
                cost_usd=cost_usd,
                left_machine=any_left_machine,
                failover_attempts=failover_attempts,
                budget_status=effective_budget_status,
                cutover_applied=cutover_applied,
            )

        raise RouteExhaustedError(request.model, attempt_errors)
