"""Unit tests for CostEstimator, SpendLedger budget math, and SQLite audit logging."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from routevault.ledger import SpendLedger
from routevault.models import AuditRecord, BudgetRule, BudgetStatus, ChatMessage
from routevault.pricing import CostEstimator, ModelRate


def test_cost_estimator_exact_and_dated_snapshot_rates() -> None:
    estimator = CostEstimator()
    # gpt-4o: $2.50 / 1M input, $10.00 / 1M output
    cost = estimator.estimate_usage_cost("openai", "gpt-4o", 1_000, 500)
    assert cost == pytest.approx(0.0075)

    # Dated snapshot prefix resolution
    snapshot_cost = estimator.estimate_usage_cost("openai", "gpt-4o-2024-08-06", 1_000, 500)
    assert snapshot_cost == pytest.approx(0.0075)

    # Groq cheap model: $0.05 / 1M input, $0.08 / 1M output
    groq_cost = estimator.estimate_usage_cost("groq", "llama-3.1-8b-instant", 10_000, 10_000)
    assert groq_cost == pytest.approx(0.0013)

    # Local stub costs $0.00
    assert estimator.estimate_usage_cost("local", "stub", 50_000, 50_000) == 0.0


def test_cost_estimator_custom_rates_and_pre_call_estimate() -> None:
    estimator = CostEstimator(
        custom_rates={("openai", "custom-ft"): ModelRate(input_per_1m=5.0, output_per_1m=15.0)}
    )
    assert estimator.estimate_usage_cost("openai", "custom-ft", 1_000_000, 0) == pytest.approx(5.0)

    messages = [ChatMessage(role="user", content="Hello world! Summarize budget routing.")]
    pre_cost = estimator.estimate_pre_call_cost("openai", "gpt-4o", messages, max_tokens=100)
    assert pre_cost > 0.0


def test_budget_math_daily_and_monthly_soft_and_hard_stops(tmp_path: Path) -> None:
    ledger = SpendLedger(tmp_path / "ledger.sqlite3")
    fixed_day = datetime(2026, 12, 10, 14, 0, 0, tzinfo=UTC)
    earlier_in_month = "2026-12-03T10:00:00Z"
    today_ts = "2026-12-10T09:30:00Z"

    ledger.upsert_budget(
        BudgetRule(
            scope_provider="openai",
            scope_model="gpt-4o",
            daily_cap_usd=0.010,
            monthly_cap_usd=0.025,
            soft_ratio=0.8,
            fallback_model="groq/llama-3.1-8b-instant",
        ),
        now=fixed_day,
    )

    # Record $0.012 earlier in the month (counts toward monthly, not today's daily)
    ledger.record_audit(
        AuditRecord(
            timestamp=earlier_in_month,
            request_id="req-1",
            requested_model="gpt-4o",
            resolved_provider="openai",
            resolved_model="gpt-4o",
            prompt_tokens=1000,
            completion_tokens=950,
            total_tokens=1950,
            cost_usd=0.012,
            left_machine=True,
            status="ok",
        )
    )

    check_initial = ledger.check_budget("openai", "gpt-4o", now=fixed_day)
    assert check_initial.status == BudgetStatus.OK
    assert check_initial.daily_spend_usd == pytest.approx(0.0)
    assert check_initial.monthly_spend_usd == pytest.approx(0.012)

    # Record $0.0085 today -> crosses 80% daily soft cap ($0.008)
    ledger.record_audit(
        AuditRecord(
            timestamp=today_ts,
            request_id="req-2",
            requested_model="gpt-4o",
            resolved_provider="openai",
            resolved_model="gpt-4o",
            prompt_tokens=1000,
            completion_tokens=600,
            total_tokens=1600,
            cost_usd=0.0085,
            left_machine=True,
            status="ok",
        )
    )

    check_soft = ledger.check_budget("openai", "gpt-4o", now=fixed_day)
    assert check_soft.status == BudgetStatus.SOFT_STOP
    assert check_soft.triggered_period == "daily"
    assert check_soft.fallback_model == "groq/llama-3.1-8b-instant"

    # Pre-call cost of $0.002 pushes projected daily spend ($0.0105) over $0.010 hard cap
    check_hard = ledger.check_budget(
        "openai", "gpt-4o", estimated_cost_usd=0.002, now=fixed_day
    )
    assert check_hard.status == BudgetStatus.HARD_STOP
    assert check_hard.triggered_period == "daily"
    assert check_hard.cap_usd == pytest.approx(0.010)


def test_provider_wide_and_global_budget_hierarchy() -> None:
    ledger = SpendLedger(":memory:")
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)

    ledger.upsert_budget(
        BudgetRule(scope_provider="anthropic", scope_model="*", daily_cap_usd=0.05),
        now=now,
    )
    ledger.upsert_budget(
        BudgetRule(scope_provider="*", scope_model="*", monthly_cap_usd=0.06),
        now=now,
    )

    ledger.record_audit(
        AuditRecord(
            timestamp="2026-12-10T11:00:00Z",
            request_id="req-a",
            requested_model="claude-3-5-sonnet-latest",
            resolved_provider="anthropic",
            resolved_model="claude-3-5-sonnet-latest",
            cost_usd=0.05,
            left_machine=True,
            status="ok",
        )
    )

    # Even a different Anthropic model is stopped by the provider-wide cap
    haiku_check = ledger.check_budget("anthropic", "claude-3-5-haiku-latest", now=now)
    assert haiku_check.status == BudgetStatus.HARD_STOP
    assert haiku_check.matched_provider == "anthropic"
    assert haiku_check.matched_model == "*"

    # Blocked attempts do not inflate billable spend
    ledger.record_audit(
        AuditRecord(
            timestamp="2026-12-10T11:05:00Z",
            request_id="req-blocked",
            requested_model="claude-3-5-haiku-latest",
            resolved_provider="anthropic",
            resolved_model="claude-3-5-haiku-latest",
            cost_usd=0.99,
            left_machine=False,
            status="hard_stopped",
        )
    )
    summary = ledger.get_spend_summary(now=now)
    assert summary["total_daily_spend_usd"] == pytest.approx(0.05)
    records = ledger.list_audit_records(limit=10)
    assert len(records) == 2
    assert records[0].status == "hard_stopped"
    assert records[0].left_machine is False
    ledger.close()
