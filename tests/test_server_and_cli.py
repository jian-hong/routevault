"""Integration tests for the FastAPI /v1/chat/completions proxy and CLI commands."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from routevault.cli import build_parser, build_router_from_args, run_cli
from routevault.config import RouteVaultPaths
from routevault.gate import EgressGate, GateMode
from routevault.ledger import SpendLedger
from routevault.models import BudgetRule, ProviderTarget
from routevault.router import RouteVaultRouter, RoutingTable
from routevault.server import create_app
from routevault.vault import KeyVault

FAST_KDF = 12_000


async def test_fastapi_stub_mode_offline_completions_ledger_and_audit(tmp_path: Path) -> None:
    paths = RouteVaultPaths.resolve(tmp_path)
    parser = build_parser()
    args = parser.parse_args(["--home", str(tmp_path), "serve", "--stub"])
    router = build_router_from_args(args, paths)
    app = create_app(router)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        health = await client.get("/health")
        assert health.status_code == 200
        assert health.json()["stub_mode"] is True
        assert health.json()["gate_mode"] == "local_only"

        models_resp = await client.get("/v1/models")
        assert models_resp.status_code == 200
        assert any(m["id"] == "openai/gpt-4o" for m in models_resp.json()["data"])

        chat_resp = await client.post(
            "/v1/chat/completions",
            json={
                "model": "openai/gpt-4o",
                "messages": [{"role": "user", "content": "Verify offline stub pipeline."}],
                "max_tokens": 48,
            },
        )
        assert chat_resp.status_code == 200
        assert chat_resp.headers["X-RouteVault-Provider"] == "openai"
        assert chat_resp.headers["X-RouteVault-Left-Machine"] == "false"
        body = chat_resp.json()
        assert body["object"] == "chat.completion"
        assert "Processed locally" in body["choices"][0]["message"]["content"]
        assert body["usage"]["total_tokens"] > 0

        summary = (await client.get("/v1/ledger/summary")).json()
        assert summary["total_daily_spend_usd"] > 0.0

        audit = (await client.get("/v1/audit?limit=5")).json()
        assert len(audit["records"]) == 1
        assert audit["records"][0]["left_machine"] is False
        assert audit["records"][0]["status"] == "ok"


@respx.mock
async def test_fastapi_proxy_failover_headers_and_hard_stop_429(tmp_path: Path) -> None:
    vault = KeyVault(tmp_path / "vault.enc.json", iterations=FAST_KDF)
    vault.set_key("openai", "rv-mock-openai-token", "pass123")
    vault.set_key("groq", "rv-mock-groq-token", "pass123")

    ledger = SpendLedger(tmp_path / "ledger.sqlite3")
    ledger.upsert_budget(BudgetRule(scope_provider="*", scope_model="*", daily_cap_usd=0.0010))

    table = RoutingTable()
    table.register(
        "default",
        [
            ProviderTarget(provider="openai", model="gpt-4o", timeout_seconds=5.0),
            ProviderTarget(provider="groq", model="llama-3.1-8b-instant", timeout_seconds=5.0),
        ],
    )
    router = RouteVaultRouter(
        routing_table=table,
        vault=vault,
        gate=EgressGate(mode=GateMode.ALLOWLIST),
        ledger=ledger,
        passphrase="pass123",
    )
    app = create_app(router)

    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(503, json={"error": {"message": "Service unavailable"}})
    )
    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-groq-proxy",
                "model": "llama-3.1-8b-instant",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK"}}],
                "usage": {
                    "prompt_tokens": 10000,
                    "completion_tokens": 10000,
                    "total_tokens": 20000,
                },
            },
        )
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        first = await client.post(
            "/v1/chat/completions",
            json={
                "model": "default",
                "messages": [{"role": "user", "content": "Hi"}],
                "max_tokens": 32,
            },
        )
        assert first.status_code == 200
        assert first.headers["X-RouteVault-Provider"] == "groq"
        assert first.headers["X-RouteVault-Failover-Attempts"] == "1"
        assert first.headers["X-RouteVault-Left-Machine"] == "true"

        # Spend is now $0.0013 > $0.0010 daily cap -> next request returns HTTP 429 hard_budget_cap
        second = await client.post(
            "/v1/chat/completions",
            json={"model": "default", "messages": [{"role": "user", "content": "Second"}]},
        )
        assert second.status_code == 429
        err_payload = second.json()
        assert err_payload["error"]["code"] == "hard_budget_cap"


async def test_fastapi_gate_blocked_returns_403_and_streaming_returns_400(tmp_path: Path) -> None:
    vault = KeyVault(tmp_path / "vault.enc.json", iterations=FAST_KDF)
    vault.set_key("openai", "rv-mock-openai-token", "pass123")
    ledger = SpendLedger(":memory:")
    router = RouteVaultRouter(
        routing_table=RoutingTable(),
        vault=vault,
        gate=EgressGate(mode=GateMode.LOCAL_ONLY),
        ledger=ledger,
        passphrase="pass123",
    )
    app = create_app(router)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        blocked = await client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o", "messages": [{"role": "user", "content": "Blocked?"}]},
        )
        assert blocked.status_code == 403
        assert blocked.json()["error"]["code"] == "leave_machine_gate_denied"

        stream_req = await client.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-4o",
                "messages": [{"role": "user", "content": "Stream?"}],
                "stream": True,
            },
        )
        assert stream_req.status_code == 400
        assert stream_req.json()["error"]["code"] == "invalid_request"
    ledger.close()


def test_cli_keys_budget_and_audit_workflow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("ROUTEVAULT_KDF_ITERATIONS", str(FAST_KDF))
    monkeypatch.setenv("ROUTEVAULT_PASSPHRASE", "cli-test-pass")

    rc_add = run_cli(
        ["--home", str(tmp_path), "keys", "add", "groq", "--key", "rv-cli-groq-secret"]
    )
    assert rc_add == 0
    capsys.readouterr()

    rc_list = run_cli(["--home", str(tmp_path), "keys", "list"])
    assert rc_list == 0
    out_list = capsys.readouterr().out
    assert out_list.strip() == "groq"

    rc_budget = run_cli(
        [
            "--home",
            str(tmp_path),
            "budget",
            "set",
            "--provider",
            "openai",
            "--model",
            "gpt-4o",
            "--daily",
            "0.05",
            "--monthly",
            "1.50",
            "--soft-ratio",
            "0.8",
            "--fallback-model",
            "groq/llama-3.1-8b-instant",
        ]
    )
    assert rc_budget == 0
    capsys.readouterr()

    rc_status = run_cli(["--home", str(tmp_path), "budget", "status", "--json"])
    assert rc_status == 0
    status_data = json.loads(capsys.readouterr().out)
    assert len(status_data["budgets"]) == 1
    assert status_data["budgets"][0]["fallback_model"] == "groq/llama-3.1-8b-instant"

    rc_rm = run_cli(["--home", str(tmp_path), "keys", "remove", "groq"])
    assert rc_rm == 0
    capsys.readouterr()

    rc_audit = run_cli(["--home", str(tmp_path), "audit", "--json"])
    assert rc_audit == 0
    assert json.loads(capsys.readouterr().out) == []


def test_cli_invalid_budget_returns_exit_code_2(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = run_cli(["--home", str(tmp_path), "budget", "set", "--provider", "openai"])
    assert rc == 2
    err_out = capsys.readouterr().err
    assert "daily_cap_usd or monthly_cap_usd" in err_out


async def test_cli_human_readable_status_and_audit_output(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = RouteVaultPaths.resolve(tmp_path)
    parser = build_parser()
    args = parser.parse_args(
        [
            "--home",
            str(tmp_path),
            "serve",
            "--stub",
            "--chain",
            "openai/gpt-4o,groq/llama-3.1-8b-instant",
        ]
    )
    router = build_router_from_args(args, paths)
    router.ledger.upsert_budget(
        BudgetRule(
            scope_provider="openai",
            scope_model="gpt-4o",
            daily_cap_usd=0.01,
            soft_ratio=0.5,
            fallback_model="groq/llama-3.1-8b-instant",
        )
    )
    app = create_app(router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.post(
            "/v1/chat/completions",
            json={"model": "default", "messages": [{"role": "user", "content": "Hello CLI"}]},
        )
        assert resp.status_code == 200

    assert run_cli(["--home", str(tmp_path), "budget", "status"]) == 0
    status_text = capsys.readouterr().out
    assert "Daily spend:" in status_text
    assert "openai/gpt-4o" in status_text

    assert run_cli(["--home", str(tmp_path), "audit", "--limit", "5"]) == 0
    audit_text = capsys.readouterr().out
    assert "openai/gpt-4o" in audit_text
    assert "egress=local" in audit_text


@respx.mock
async def test_missing_primary_key_fails_over_to_configured_secondary_provider(
    tmp_path: Path,
) -> None:
    vault = KeyVault(tmp_path / "vault.enc.json", iterations=FAST_KDF)
    vault.set_key("groq", "rv-only-groq-secret", "pass123")

    table = RoutingTable()
    table.register(
        "*",
        [
            ProviderTarget(provider="openai", model="gpt-4o"),
            ProviderTarget(provider="groq", model="llama-3.1-8b-instant"),
        ],
    )
    router = RouteVaultRouter(
        routing_table=table,
        vault=vault,
        gate=EgressGate(mode=GateMode.ALLOWLIST),
        ledger=SpendLedger(":memory:"),
        passphrase="pass123",
    )

    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-fallback-key",
                "model": "llama-3.1-8b-instant",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "Groq!"}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
            },
        )
    )

    app = create_app(router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o", "messages": [{"role": "user", "content": "Fallback key"}]},
        )
        assert resp.status_code == 200
        assert resp.headers["X-RouteVault-Provider"] == "groq"
        assert resp.headers["X-RouteVault-Failover-Attempts"] == "1"
