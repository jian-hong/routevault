"""Unit and respx integration tests for RoutingTable, adapters, failover, and hard-stop."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx

from routevault.exceptions import (
    BudgetHardStopError,
    ErrorClass,
    GateDeniedError,
    RouteExhaustedError,
    UpstreamProviderError,
)
from routevault.gate import EgressGate, GateMode
from routevault.ledger import SpendLedger
from routevault.models import (
    BudgetRule,
    BudgetStatus,
    ChatCompletionRequest,
    ChatMessage,
    ProviderTarget,
)
from routevault.router import RouteVaultRouter, RoutingTable
from routevault.vault import KeyVault

FAST_KDF = 12_000


def _build_vault(tmp_path: Path, passphrase: str = "test-pass") -> KeyVault:
    vault = KeyVault(tmp_path / "vault.enc.json", iterations=FAST_KDF)
    vault.set_key("openai", "rv-mock-openai-token", passphrase)
    vault.set_key("anthropic", "rv-mock-anthropic-token", passphrase)
    vault.set_key("groq", "rv-mock-groq-token", passphrase)
    return vault


def test_routing_table_alias_inference_and_wildcard_dedup() -> None:
    table = RoutingTable(default_timeout_seconds=12.0)
    table.register(
        "*",
        [
            ProviderTarget(provider="openai", model="gpt-4o", timeout_seconds=10.0),
            ProviderTarget(
                provider="anthropic", model="claude-3-5-sonnet-latest", timeout_seconds=15.0
            ),
            ProviderTarget(provider="groq", model="llama-3.1-8b-instant", timeout_seconds=8.0),
        ],
    )
    table.register(
        "fast",
        [ProviderTarget(provider="groq", model="llama-3.1-8b-instant", timeout_seconds=5.0)],
    )

    fast_chain = table.resolve("fast")
    assert len(fast_chain) == 1
    assert fast_chain[0].provider == "groq"

    inferred_chain = table.resolve("gpt-4o")
    assert [(t.provider, t.model) for t in inferred_chain] == [
        ("openai", "gpt-4o"),
        ("anthropic", "claude-3-5-sonnet-latest"),
        ("groq", "llama-3.1-8b-instant"),
    ]

    claude_chain = table.resolve("anthropic/claude-3-5-haiku-latest")
    assert claude_chain[0].provider == "anthropic"
    assert claude_chain[0].model == "claude-3-5-haiku-latest"
    assert len(claude_chain) == 4


@respx.mock
async def test_failover_across_openai_timeout_anthropic_503_to_groq_success(
    tmp_path: Path,
) -> None:
    vault = _build_vault(tmp_path)
    ledger = SpendLedger(":memory:")
    table = RoutingTable()
    table.register(
        "smart",
        [
            ProviderTarget(provider="openai", model="gpt-4o", timeout_seconds=3.0),
            ProviderTarget(
                provider="anthropic", model="claude-3-5-sonnet-latest", timeout_seconds=4.0
            ),
            ProviderTarget(provider="groq", model="llama-3.3-70b-versatile", timeout_seconds=4.0),
        ],
    )
    router = RouteVaultRouter(
        routing_table=table,
        vault=vault,
        gate=EgressGate(mode=GateMode.ALLOWLIST),
        ledger=ledger,
        passphrase="test-pass",
    )

    respx.post("https://api.openai.com/v1/chat/completions").mock(
        side_effect=httpx.ReadTimeout("openai read timeout")
    )
    respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            503, json={"error": {"message": "Anthropic overloaded"}}
        )
    )
    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-groq-001",
                "object": "chat.completion",
                "created": 1765353600,
                "model": "llama-3.3-70b-versatile",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Failover succeeded on Groq."},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 50,
                    "total_tokens": 150,
                },
            },
        )
    )

    req = ChatCompletionRequest(
        model="smart",
        messages=[ChatMessage(role="user", content="Explain failover.")],
    )
    result = await router.dispatch(req)

    assert result.provider == "groq"
    assert result.resolved_model == "llama-3.3-70b-versatile"
    assert result.failover_attempts == 2
    assert result.left_machine is True
    assert result.response.choices[0].message.content == "Failover succeeded on Groq."

    audit = ledger.list_audit_records(limit=5)
    assert len(audit) == 1
    assert audit[0].resolved_provider == "groq"
    assert audit[0].failover_attempts == 2
    assert audit[0].left_machine is True
    assert audit[0].status == "ok"
    ledger.close()


@respx.mock
async def test_anthropic_adapter_system_prompt_and_usage_normalization(tmp_path: Path) -> None:
    vault = _build_vault(tmp_path)
    ledger = SpendLedger(":memory:")
    table = RoutingTable()
    router = RouteVaultRouter(
        routing_table=table,
        vault=vault,
        gate=EgressGate(mode=GateMode.ALLOWLIST),
        ledger=ledger,
        passphrase="test-pass",
    )

    anthropic_route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "msg_anthropic_123",
                "type": "message",
                "role": "assistant",
                "model": "claude-3-5-sonnet-latest",
                "content": [{"type": "text", "text": "Normalized Claude reply."}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 200, "output_tokens": 100},
            },
        )
    )

    req = ChatCompletionRequest(
        model="claude-3-5-sonnet-latest",
        messages=[
            ChatMessage(role="system", content="Be concise."),
            ChatMessage(role="user", content="Hello Claude"),
        ],
        max_tokens=128,
    )
    result = await router.dispatch(req)

    assert anthropic_route.called
    sent_json = anthropic_route.calls.last.request.content.decode("utf-8")
    assert '"system":"Be concise."' in sent_json or '"system": "Be concise."' in sent_json

    assert result.provider == "anthropic"
    assert result.response.choices[0].message.content == "Normalized Claude reply."
    assert result.response.usage.prompt_tokens == 200
    assert result.response.usage.completion_tokens == 100
    assert result.response.usage.total_tokens == 300
    # 200 * $3/1M + 100 * $15/1M = $0.0006 + $0.0015 = $0.0021
    assert result.cost_usd == pytest.approx(0.0021)
    ledger.close()


@respx.mock
async def test_non_retryable_400_does_not_failover(tmp_path: Path) -> None:
    vault = _build_vault(tmp_path)
    ledger = SpendLedger(":memory:")
    table = RoutingTable()
    table.register(
        "chain",
        [
            ProviderTarget(provider="openai", model="gpt-4o"),
            ProviderTarget(provider="groq", model="llama-3.1-8b-instant"),
        ],
    )
    router = RouteVaultRouter(
        routing_table=table,
        vault=vault,
        gate=EgressGate(mode=GateMode.ALLOWLIST),
        ledger=ledger,
        passphrase="test-pass",
    )

    openai_mock = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            400, json={"error": {"message": "Invalid parameter combination"}}
        )
    )
    groq_mock = respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={})
    )

    req = ChatCompletionRequest(
        model="chain",
        messages=[ChatMessage(role="user", content="Bad payload")],
    )
    with pytest.raises(UpstreamProviderError) as exc_info:
        await router.dispatch(req)

    assert exc_info.value.error_class == ErrorClass.INVALID_REQUEST
    assert openai_mock.called
    assert not groq_mock.called
    ledger.close()


@respx.mock
async def test_soft_budget_cutover_and_hard_budget_stop_blocks_egress(tmp_path: Path) -> None:
    vault = _build_vault(tmp_path)
    ledger = SpendLedger(":memory:")
    fixed_now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)

    # Set $0.010 daily cap on openai/gpt-4o, soft ratio 0.5 ($0.005) -> cutover to groq
    ledger.upsert_budget(
        BudgetRule(
            scope_provider="openai",
            scope_model="gpt-4o",
            daily_cap_usd=0.010,
            soft_ratio=0.5,
            fallback_model="groq/llama-3.1-8b-instant",
        ),
        now=fixed_now,
    )
    # Also set global daily hard cap at $0.0082
    ledger.upsert_budget(
        BudgetRule(scope_provider="*", scope_model="*", daily_cap_usd=0.0082),
        now=fixed_now,
    )

    router = RouteVaultRouter(
        routing_table=RoutingTable(),
        vault=vault,
        gate=EgressGate(mode=GateMode.ALLOWLIST),
        ledger=ledger,
        passphrase="test-pass",
    )

    # First call on openai/gpt-4o: 1000 in ($0.0025) + 550 out ($0.0055) = $0.0080
    openai_mock = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "model": "gpt-4o",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "First"}}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 550, "total_tokens": 1550},
            },
        )
    )
    # Second call cuts over to groq/llama-3.1-8b-instant: 2000 in ($0.0001) + 1500 out ($0.00012)
    groq_mock = respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-2",
                "model": "llama-3.1-8b-instant",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "Cutover"}}],
                "usage": {"prompt_tokens": 2000, "completion_tokens": 1500, "total_tokens": 3500},
            },
        )
    )

    req = ChatCompletionRequest(
        model="openai/gpt-4o",
        messages=[ChatMessage(role="user", content="Hi")],
        max_tokens=32,
    )

    first = await router.dispatch(req, now=fixed_now)
    assert first.provider == "openai"
    assert first.cutover_applied is False
    assert first.cost_usd == pytest.approx(0.0080)

    # Spend is now $0.0080 >= $0.0050 soft cap on gpt-4o -> automatically cuts over to Groq!
    second = await router.dispatch(req, now=fixed_now)
    assert second.provider == "groq"
    assert second.resolved_model == "llama-3.1-8b-instant"
    assert second.cutover_applied is True
    assert second.budget_status == BudgetStatus.SOFT_STOP
    assert groq_mock.called

    # Total daily spend is now $0.00822 >= $0.0082 global hard cap -> hard stop BEFORE network!
    openai_calls_before = openai_mock.call_count
    groq_calls_before = groq_mock.call_count
    with pytest.raises(BudgetHardStopError, match="Hard daily budget cap reached"):
        await router.dispatch(req, now=fixed_now)

    assert openai_mock.call_count == openai_calls_before
    assert groq_mock.call_count == groq_calls_before

    records = ledger.list_audit_records(limit=5)
    assert records[0].status == "hard_stopped"
    assert records[0].left_machine is False
    assert records[1].status == "soft_degraded"
    ledger.close()


@respx.mock
async def test_route_exhausted_and_gate_block_recorded_in_audit(tmp_path: Path) -> None:
    vault = _build_vault(tmp_path)
    ledger = SpendLedger(":memory:")
    table = RoutingTable()
    table.register(
        "ha",
        [
            ProviderTarget(provider="openai", model="gpt-4o"),
            ProviderTarget(provider="groq", model="llama-3.1-8b-instant"),
        ],
    )

    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(429, json={"error": {"message": "Rate limit"}})
    )
    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(502, json={"error": {"message": "Bad gateway"}})
    )

    router = RouteVaultRouter(
        routing_table=table,
        vault=vault,
        gate=EgressGate(mode=GateMode.ALLOWLIST),
        ledger=ledger,
        passphrase="test-pass",
    )
    req = ChatCompletionRequest(
        model="ha", messages=[ChatMessage(role="user", content="Ping")]
    )
    with pytest.raises(RouteExhaustedError):
        await router.dispatch(req)

    local_only_router = RouteVaultRouter(
        routing_table=table,
        vault=vault,
        gate=EgressGate(mode=GateMode.LOCAL_ONLY),
        ledger=ledger,
        passphrase="test-pass",
    )
    with pytest.raises(GateDeniedError):
        await local_only_router.dispatch(req)

    audits = ledger.list_audit_records(limit=5)
    assert audits[0].status == "gate_blocked"
    assert audits[0].left_machine is False
    assert audits[1].status == "upstream_error"
    assert audits[1].failover_attempts == 1
    ledger.close()
