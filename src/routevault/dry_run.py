"""Dry-run route planning without upstream network calls or API key decryption."""

from __future__ import annotations

from datetime import datetime

from routevault.adapters import ProviderAdapter, StubAdapter
from routevault.exceptions import GateDeniedError
from routevault.gate import EgressGate
from routevault.ledger import SpendLedger
from routevault.models import (
    BudgetStatus,
    ChatCompletionRequest,
    DryRunHop,
    DryRunReport,
    ProviderTarget,
)
from routevault.pricing import CostEstimator
from routevault.targets import parse_model_or_target
from routevault.vault import KeyVault


def provider_key_available(
    vault: KeyVault,
    passphrase: str,
    provider: str,
    *,
    stub_mode: bool,
) -> bool | None:
    """Return whether a vault key exists; None when the passphrase is unavailable."""
    if stub_mode or provider == "local":
        return True
    if not passphrase or not vault.exists():
        return None
    try:
        return provider.strip().lower() in vault.list_providers(passphrase)
    except Exception:
        return None


def _adapter_for_target(
    adapters: dict[str, ProviderAdapter],
    target: ProviderTarget,
    *,
    stub_mode: bool,
) -> ProviderAdapter:
    if stub_mode or target.provider == "local":
        return StubAdapter(provider_name=target.provider)
    adapter = adapters.get(target.provider)
    if adapter is None:
        raise ValueError(f"Unsupported provider '{target.provider}'")
    return adapter


def _apply_soft_cutover(
    ledger: SpendLedger,
    estimator: CostEstimator,
    target: ProviderTarget,
    request: ChatCompletionRequest,
    now: datetime | None,
) -> tuple[ProviderTarget, bool]:
    cutover_applied = False
    initial_check = ledger.check_budget(
        provider=target.provider,
        model=target.model,
        estimated_cost_usd=0.0,
        now=now,
    )
    if initial_check.status == BudgetStatus.SOFT_STOP and initial_check.fallback_model:
        fallback_target = parse_model_or_target(
            initial_check.fallback_model,
            default_timeout=target.timeout_seconds,
        )
        if (fallback_target.provider, fallback_target.model.lower()) != (
            target.provider,
            target.model.lower(),
        ):
            fb_pre_cost = estimator.estimate_pre_call_cost(
                provider=fallback_target.provider,
                model=fallback_target.model,
                messages=request.messages,
                max_tokens=request.max_tokens,
            )
            fb_check = ledger.check_budget(
                provider=fallback_target.provider,
                model=fallback_target.model,
                estimated_cost_usd=fb_pre_cost,
                now=now,
            )
            if fb_check.status != BudgetStatus.HARD_STOP:
                return fallback_target, True
    return target, cutover_applied


def plan_dry_run(
    *,
    request: ChatCompletionRequest,
    targets: list[ProviderTarget],
    vault: KeyVault,
    gate: EgressGate,
    ledger: SpendLedger,
    estimator: CostEstimator,
    adapters: dict[str, ProviderAdapter],
    passphrase: str,
    stub_mode: bool,
    now: datetime | None = None,
) -> DryRunReport:
    """Simulate routing, budget, and gate checks without outbound traffic or key release."""
    if request.stream:
        return DryRunReport(
            requested_model=request.model,
            detail="Streaming is not enabled in MVP; set stream=false",
        )

    hops: list[DryRunHop] = []
    selected_provider: str | None = None
    selected_model: str | None = None
    cutover_applied = False
    budget_status = BudgetStatus.OK
    would_hard_stop = False
    would_leave_machine = False
    estimated_cost_usd = 0.0

    for idx, candidate in enumerate(targets):
        target, hop_cutover = _apply_soft_cutover(ledger, estimator, candidate, request, now)
        if hop_cutover:
            cutover_applied = True

        pre_cost = estimator.estimate_pre_call_cost(
            provider=target.provider,
            model=target.model,
            messages=request.messages,
            max_tokens=request.max_tokens,
        )
        budget_check = ledger.check_budget(
            provider=target.provider,
            model=target.model,
            estimated_cost_usd=pre_cost,
            now=now,
        )
        if budget_check.status == BudgetStatus.HARD_STOP:
            would_hard_stop = True
            hops.append(
                DryRunHop(
                    hop_index=idx,
                    provider=target.provider,
                    model=target.model,
                    endpoint_url="",
                    budget_status=BudgetStatus.HARD_STOP,
                    estimated_cost_usd=pre_cost,
                    gate_allowed=False,
                    left_machine=False,
                    ready=False,
                )
            )
            if idx == 0:
                return DryRunReport(
                    requested_model=request.model,
                    selected_provider=target.provider,
                    selected_model=target.model,
                    cutover_applied=cutover_applied,
                    budget_status=BudgetStatus.HARD_STOP,
                    would_hard_stop=True,
                    estimated_cost_usd=pre_cost,
                    hops=hops,
                    detail="Hard budget cap would block this request",
                )
            continue

        adapter = _adapter_for_target(adapters, target, stub_mode=stub_mode)
        endpoint_url = adapter.endpoint_url(target.base_url)
        gate_allowed = True
        left_machine = False
        gate_reason: str | None = None
        try:
            egress = gate.authorize(target.provider, endpoint_url)
            left_machine = egress.left_machine
        except GateDeniedError as exc:
            gate_allowed = False
            gate_reason = str(exc)

        key_available = provider_key_available(
            vault, passphrase, target.provider, stub_mode=stub_mode
        )
        ready = gate_allowed
        if not stub_mode and target.provider != "local" and left_machine:
            ready = ready and key_available is True

        hop = DryRunHop(
            hop_index=idx,
            provider=target.provider,
            model=target.model,
            endpoint_url=endpoint_url,
            budget_status=budget_check.status,
            estimated_cost_usd=pre_cost,
            gate_allowed=gate_allowed,
            left_machine=left_machine,
            key_available=key_available,
            gate_reason=gate_reason,
            ready=ready,
        )
        hops.append(hop)

        if ready and selected_provider is None:
            selected_provider = target.provider
            selected_model = target.model
            budget_status = (
                BudgetStatus.SOFT_STOP
                if (hop_cutover or budget_check.status == BudgetStatus.SOFT_STOP)
                else BudgetStatus.OK
            )
            estimated_cost_usd = pre_cost
            would_leave_machine = left_machine
            break

        if not gate_allowed and key_available is False:
            continue
        if key_available is False and left_machine:
            continue

    if selected_provider is None and hops:
        first = hops[0]
        return DryRunReport(
            requested_model=request.model,
            selected_provider=first.provider,
            selected_model=first.model,
            cutover_applied=cutover_applied,
            budget_status=first.budget_status,
            would_hard_stop=would_hard_stop,
            would_leave_machine=first.left_machine,
            estimated_cost_usd=first.estimated_cost_usd,
            hops=hops,
            detail=first.gate_reason or "No ready hop in failover chain",
        )

    return DryRunReport(
        requested_model=request.model,
        selected_provider=selected_provider,
        selected_model=selected_model,
        cutover_applied=cutover_applied,
        budget_status=budget_status,
        would_hard_stop=would_hard_stop,
        would_leave_machine=would_leave_machine,
        estimated_cost_usd=estimated_cost_usd,
        hops=hops,
    )
