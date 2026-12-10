#!/usr/bin/env python3
"""Render README benchmark chart PNG from committed JSON results."""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib.pyplot as plt


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    latency_path = root / "benchmarks" / "results" / "latency_benchmark.json"
    out_path = root / "assets" / "latency_overhead_chart.png"
    data = json.loads(latency_path.read_text(encoding="utf-8"))
    labels = ["p50", "p95", "mean"]
    direct = [data["direct_stub_ms"][k] for k in labels]
    proxy = [data["proxy_asgi_ms"][k] for k in labels]
    overhead = [data["overhead_ms"][k] for k in labels]

    fig, ax = plt.subplots(figsize=(8, 4.5), dpi=120)
    x = range(len(labels))
    width = 0.25
    ax.bar([i - width for i in x], direct, width=width, label="Direct stub (ms)")
    ax.bar(list(x), proxy, width=width, label="FastAPI proxy ASGI (ms)")
    ax.bar([i + width for i in x], overhead, width=width, label="Overhead (ms)")
    ax.set_xticks(list(x))
    ax.set_xticklabels(labels)
    ax.set_ylabel("Milliseconds")
    ax.set_title(
        "RouteVault offline stub latency (recorded " + str(data.get("recorded_at", "")) + ")"
    )
    ax.legend(loc="upper left")
    ax.grid(axis="y", linestyle="--", alpha=0.4)
    fig.tight_layout()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path)
    plt.close(fig)
    print(f"Wrote {out_path}")


if __name__ == "__main__":
    main()
