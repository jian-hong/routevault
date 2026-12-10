"""Tests for offline dry-run route inspection."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from routevault.gate import EgressGate, GateMode
from routevault.ledger import SpendLedger
from routevault.models import BudgetRule, BudgetStatus, ChatCompletionRequest, ChatMessage
from routevault.router import RouteVaultRouter, RoutingTable
from routevault.server import create_app
from routevault.vault import KeyVault

FAST_KDF = 12_000


def test_dry_run_stub_never_leaves_machine_and_reports_hops(tmp_path: Path) -> None:
    vault = KeyVault(tmp_path / "vault.enc.json", iterations=FAST_KDF)
    ledger = SpendLedger(":memory:")
    router = RouteVaultRouter(
        routing_table=RoutingTable(),
        vault=vault,
        gate=EgressGate(mode=GateMode.LOCAL_ONLY),
        ledger=ledger,
        stub_mode=True,
    )
    report = router.inspect(
        ChatCompletionRequest(
            model="openai/gpt-4o",
            messages=[ChatMessage(role="user", content="Inspect")],
        )
    )
    assert report.object == "routevault.dry_run"
    assert report.selected_provider == "openai"
    assert report.would_leave_machine is False
    assert report.hops[0].ready is True
    ledger.close()


def test_dry_run_hard_budget_blocks_without_network(tmp_path: Path) -> None:
    ledger = SpendLedger(":memory:")
    ledger.upsert_budget(BudgetRule(scope_provider="*", scope_model="*", daily_cap_usd=0.0001))
    router = RouteVaultRouter(
        routing_table=RoutingTable(),
        vault=KeyVault(tmp_path / "vault.enc.json", iterations=FAST_KDF),
        gate=EgressGate(mode=GateMode.ALLOWLIST),
        ledger=ledger,
        stub_mode=True,
    )
    report = router.inspect(
        ChatCompletionRequest(
            model="gpt-4o",
            messages=[ChatMessage(role="user", content="x" * 5000)],
            max_tokens=512,
        )
    )
    assert report.would_hard_stop is True
    assert report.budget_status == BudgetStatus.HARD_STOP
    ledger.close()


async def test_dry_run_http_header_and_endpoint(tmp_path: Path) -> None:
    router = RouteVaultRouter(
        routing_table=RoutingTable(),
        vault=KeyVault(tmp_path / "vault.enc.json", iterations=FAST_KDF),
        gate=EgressGate(mode=GateMode.LOCAL_ONLY),
        ledger=SpendLedger(":memory:"),
        stub_mode=True,
    )
    app = create_app(router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        header_resp = await client.post(
            "/v1/chat/completions",
            headers={"X-RouteVault-Dry-Run": "true"},
            json={"model": "gpt-4o", "messages": [{"role": "user", "content": "Hi"}]},
        )
        endpoint_resp = await client.post(
            "/v1/dry-run",
            json={"model": "gpt-4o", "messages": [{"role": "user", "content": "Hi"}]},
        )
    assert header_resp.status_code == 200
    assert header_resp.json()["object"] == "routevault.dry_run"
    assert endpoint_resp.status_code == 200
    assert endpoint_resp.json()["would_leave_machine"] is False


def test_cli_dry_run_json_output(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from routevault.cli import run_cli

    assert (
        run_cli(
            [
                "--home",
                str(tmp_path),
                "dry-run",
                "--stub",
                "--model",
                "gpt-4o",
                "--json",
            ]
        )
        == 0
    )
    payload = __import__("json").loads(capsys.readouterr().out)
    assert payload["object"] == "routevault.dry_run"
    assert payload["would_leave_machine"] is False


def test_dry_run_remote_gate_denied_without_passphrase(tmp_path: Path) -> None:
    vault = KeyVault(tmp_path / "vault.enc.json", iterations=FAST_KDF)
    router = RouteVaultRouter(
        routing_table=RoutingTable(),
        vault=vault,
        gate=EgressGate(mode=GateMode.ALLOWLIST),
        ledger=SpendLedger(":memory:"),
        passphrase="",
        stub_mode=False,
    )
    report = router.inspect(
        ChatCompletionRequest(
            model="openai/gpt-4o",
            messages=[ChatMessage(role="user", content="Hi")],
        )
    )
    hop = report.hops[0]
    assert hop.gate_allowed is True
    assert hop.left_machine is True
    assert hop.key_available is None
    assert hop.ready is False
