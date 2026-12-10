#!/usr/bin/env python3
"""Measure local proxy overhead vs direct in-process stub dispatch (offline, no API keys)."""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx

from routevault.adapters import StubAdapter
from routevault.gate import EgressGate, GateMode
from routevault.ledger import SpendLedger
from routevault.models import ChatCompletionRequest, ChatMessage
from routevault.router import RouteVaultRouter, RoutingTable
from routevault.server import create_app
from routevault.vault import KeyVault


@dataclass(slots=True)
class LatencySample:
    direct_stub_ms: float
    proxy_asgi_ms: float


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = (len(ordered) - 1) * pct
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    weight = rank - low
    return ordered[low] * (1 - weight) + ordered[high] * weight


async def _run_benchmark(iterations: int, warmup: int) -> dict[str, object]:
    router = RouteVaultRouter(
        routing_table=RoutingTable(),
        vault=KeyVault(Path(tempfile.mkdtemp()) / "vault.enc.json", iterations=12_000),
        gate=EgressGate(mode=GateMode.LOCAL_ONLY),
        ledger=SpendLedger(":memory:"),
        stub_mode=True,
    )
    app = create_app(router)
    adapter = StubAdapter(provider_name="openai")
    request = ChatCompletionRequest(
        model="openai/gpt-4o",
        messages=[ChatMessage(role="user", content="Benchmark latency sample message.")],
        max_tokens=32,
    )
    samples: list[LatencySample] = []

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://benchmark.local",
    ) as client:
        for _ in range(warmup):
            await adapter.complete(
                client=client,
                request=request,
                model="gpt-4o",
                api_key=None,
                timeout_seconds=5.0,
            )
            await client.post(
                "/v1/chat/completions",
                json=request.model_dump(),
            )

        async with httpx.AsyncClient() as raw_client:
            for _ in range(iterations):
                t0 = time.perf_counter()
                await adapter.complete(
                    client=raw_client,
                    request=request,
                    model="gpt-4o",
                    api_key=None,
                    timeout_seconds=5.0,
                )
                direct_ms = (time.perf_counter() - t0) * 1000.0

                t1 = time.perf_counter()
                resp = await client.post("/v1/chat/completions", json=request.model_dump())
                resp.raise_for_status()
                proxy_ms = (time.perf_counter() - t1) * 1000.0
                samples.append(LatencySample(direct_stub_ms=direct_ms, proxy_asgi_ms=proxy_ms))

    direct = [s.direct_stub_ms for s in samples]
    proxy = [s.proxy_asgi_ms for s in samples]
    overhead = [p - d for p, d in zip(proxy, direct, strict=True)]
    recorded_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "benchmark": "local_stub_proxy_overhead",
        "recorded_at": recorded_at,
        "environment_note": (
            "Cursor Cloud Agent Ubuntu VM, Python 3.12, offline stub mode, "
            "httpx ASGITransport to FastAPI"
        ),
        "iterations": iterations,
        "warmup": warmup,
        "direct_stub_ms": {
            "p50": round(_percentile(direct, 0.50), 3),
            "p95": round(_percentile(direct, 0.95), 3),
            "mean": round(statistics.mean(direct), 3),
        },
        "proxy_asgi_ms": {
            "p50": round(_percentile(proxy, 0.50), 3),
            "p95": round(_percentile(proxy, 0.95), 3),
            "mean": round(statistics.mean(proxy), 3),
        },
        "overhead_ms": {
            "p50": round(_percentile(overhead, 0.50), 3),
            "p95": round(_percentile(overhead, 0.95), 3),
            "mean": round(statistics.mean(overhead), 3),
        },
        "samples": [asdict(s) for s in samples],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iterations", type=int, default=200)
    parser.add_argument("--warmup", type=int, default=20)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("benchmarks/results/latency_benchmark.json"),
    )
    args = parser.parse_args()
    payload = asyncio.run(_run_benchmark(args.iterations, args.warmup))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
