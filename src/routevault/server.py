"""FastAPI OpenAI-compatible /v1/chat/completions proxy and local ledger endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Header, Query
from fastapi.responses import JSONResponse

from routevault.exceptions import (
    BudgetHardStopError,
    ErrorClass,
    GateDeniedError,
    KeyNotFoundError,
    RouteExhaustedError,
    UpstreamProviderError,
    VaultError,
)
from routevault.models import ChatCompletionRequest
from routevault.pricing import BUILTIN_RATES
from routevault.router import RouteVaultRouter
from routevault.version import __version__


def _openai_error_response(
    status_code: int,
    message: str,
    error_type: str,
    code: str,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "message": message,
                "type": error_type,
                "param": None,
                "code": code,
            }
        },
    )


def _upstream_status_code(error_class: ErrorClass, raw_status: int | None) -> int:
    if error_class == ErrorClass.INVALID_REQUEST:
        return 400
    if error_class == ErrorClass.AUTH_ERROR:
        return 401
    if error_class == ErrorClass.RATE_LIMIT:
        return 429
    if error_class == ErrorClass.TIMEOUT:
        return 504
    if raw_status is not None and 400 <= raw_status < 600:
        return raw_status
    return 502


def create_app(router: RouteVaultRouter) -> FastAPI:
    """Construct the FastAPI application bound to a configured RouteVaultRouter."""
    app = FastAPI(
        title="RouteVault",
        version=__version__,
        description=(
            "Local-first OpenAI-compatible LLM router with per-model budgets, "
            "failover, and a leave-machine gate for API keys."
        ),
    )
    app.state.router = router

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "gate_mode": router.gate.mode.value,
            "stub_mode": router.stub_mode,
        }

    @app.get("/v1/models")
    async def list_models() -> dict[str, Any]:
        models = [
            {
                "id": f"{provider}/{model}",
                "object": "model",
                "owned_by": provider,
            }
            for (provider, model) in sorted(BUILTIN_RATES.keys())
        ]
        return {"object": "list", "data": models}

    @app.post("/v1/dry-run")
    async def dry_run_endpoint(payload: ChatCompletionRequest) -> dict[str, object]:
        return router.inspect(payload).model_dump()

    @app.post("/v1/chat/completions", response_model=None)
    async def chat_completions(
        payload: ChatCompletionRequest,
        x_routevault_dry_run: str | None = Header(default=None, alias="X-RouteVault-Dry-Run"),
    ) -> JSONResponse:
        if x_routevault_dry_run and x_routevault_dry_run.strip().lower() in {"1", "true", "yes"}:
            return JSONResponse(status_code=200, content=router.inspect(payload).model_dump())
        try:
            result = await router.dispatch(payload)
        except BudgetHardStopError as exc:
            return _openai_error_response(
                status_code=429,
                message=str(exc),
                error_type="budget_exceeded",
                code="hard_budget_cap",
            )
        except GateDeniedError as exc:
            return _openai_error_response(
                status_code=403,
                message=str(exc),
                error_type="egress_blocked",
                code="leave_machine_gate_denied",
            )
        except (KeyNotFoundError, VaultError) as exc:
            return _openai_error_response(
                status_code=401,
                message=str(exc),
                error_type="vault_error",
                code="key_unavailable",
            )
        except UpstreamProviderError as exc:
            return _openai_error_response(
                status_code=_upstream_status_code(exc.error_class, exc.status_code),
                message=str(exc),
                error_type="upstream_error",
                code=exc.error_class.value,
            )
        except RouteExhaustedError as exc:
            return _openai_error_response(
                status_code=502,
                message=str(exc),
                error_type="route_exhausted",
                code="all_providers_failed",
            )
        except ValueError as exc:
            return _openai_error_response(
                status_code=400,
                message=str(exc),
                error_type="invalid_request_error",
                code="invalid_route_target",
            )

        headers = {
            "X-RouteVault-Provider": result.provider,
            "X-RouteVault-Model": result.resolved_model,
            "X-RouteVault-Cost-USD": f"{result.cost_usd:.8f}",
            "X-RouteVault-Left-Machine": "true" if result.left_machine else "false",
            "X-RouteVault-Failover-Attempts": str(result.failover_attempts),
            "X-RouteVault-Budget-Status": result.budget_status.value,
            "X-RouteVault-Cutover": "true" if result.cutover_applied else "false",
        }
        return JSONResponse(
            status_code=200,
            content=result.response.model_dump(),
            headers=headers,
        )

    @app.get("/v1/ledger/summary")
    async def ledger_summary() -> dict[str, Any]:
        return router.ledger.get_spend_summary()

    @app.get("/v1/audit")
    async def audit_logs(limit: int = Query(default=20, ge=1, le=500)) -> dict[str, Any]:
        records = router.ledger.list_audit_records(limit=limit)
        return {"records": [rec.model_dump() for rec in records]}

    return app
