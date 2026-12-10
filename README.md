# routevault

A local-first OpenAI-compatible LLM router with encrypted keys, egress gate, per-model budgets, failover, and SQLite audit logging.

![RouteVault offline quickstart: budget cap, soft cutover, audit log](assets/demo.gif)

[![CI](https://github.com/jian-hong/routevault/actions/workflows/ci.yml/badge.svg)](https://github.com/jian-hong/routevault/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/jian-hong/routevault/blob/main/LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)

**Author:** Jian Hong (Gerald) Oo

## Why

Teams want OpenAI-compatible SDKs and tools, but production traffic needs local guardrails before packets leave the laptop.
RouteVault sits on `localhost` with an encrypted key vault, a leave-machine egress gate, per-model spend caps, and failover across providers.
Every request is audited in SQLite with token estimates, USD cost, and whether traffic left the machine.

## 60-second quickstart (offline, no API keys)

Verified in CI by `bash scripts/smoke_readme_quickstart.sh`.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e .

routevault budget set \
  --provider openai \
  --model gpt-4o \
  --daily 0.0005 \
  --soft-ratio 0.5 \
  --fallback-model groq/llama-3.1-8b-instant

routevault serve --stub --port 8000
```

In another terminal:

```bash
curl -fsS http://127.0.0.1:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "openai/gpt-4o",
    "messages": [{"role": "user", "content": "Summarize service health."}],
    "max_tokens": 40
  }'

routevault budget status
routevault audit --limit 10
```

Inspect a route without network or key release:

```bash
routevault dry-run --stub --model openai/gpt-4o --message "Plan only"
```

## Features

- **OpenAI-compatible proxy:** `POST /v1/chat/completions`, `GET /v1/models`, health, ledger, and audit endpoints.
- **Encrypted vault:** `routevault keys add|list|remove` with `PBKDF2-HMAC-SHA256` + `AES-256-GCM` (`0600` files).
- **Egress gate:** `allowlist`, `local_only`, and `deny_all` with canonical HTTPS host checks before key decryption.
- **Budgets:** Daily and monthly USD caps per provider/model with soft cutover and hard stop (`HTTP 429`).
- **Failover:** Ordered OpenAI, Anthropic, and Groq adapters with timeout and error-class routing (`respx` tested).
- **Dry-run:** `POST /v1/dry-run`, header `X-RouteVault-Dry-Run: true`, and `routevault dry-run`.
- **Offline stub:** `--stub` mode for CI, demos, and quickstart with zero provider credentials.

## Architecture

```mermaid
flowchart LR
  client[OpenAI client / curl]
  api[FastAPI /v1/chat/completions]
  router[RouteVaultRouter]
  gate[EgressGate]
  vault[(KeyVault encrypted)]
  ledger[(SQLite SpendLedger)]
  adapters[Provider adapters]
  upstream[OpenAI / Anthropic / Groq APIs]

  client --> api --> router
  router --> ledger
  router --> gate
  gate --> vault
  gate --> adapters
  adapters --> upstream
  router --> ledger
```

## Benchmarks and quality metrics

Numbers below come from committed result files (re-run commands in [benchmarks/README.md](benchmarks/README.md)).

| Metric | Value | Source |
| --- | --- | --- |
| Automated tests | 26 | [benchmarks/results/repo_metrics.json](benchmarks/results/repo_metrics.json) (`recorded_at`: 2026-12-10T08:42:40Z) |
| Line coverage (`routevault`) | 88.49% | [benchmarks/results/repo_metrics.json](benchmarks/results/repo_metrics.json) |
| Direct stub adapter p50 latency | 0.025 ms | [benchmarks/results/latency_benchmark.json](benchmarks/results/latency_benchmark.json) (`recorded_at`: 2026-12-10T08:42:46Z) |
| FastAPI proxy (ASGI) p50 latency | 15.88 ms | [benchmarks/results/latency_benchmark.json](benchmarks/results/latency_benchmark.json) |
| Proxy overhead p50 (ASGI minus stub) | 15.853 ms | [benchmarks/results/latency_benchmark.json](benchmarks/results/latency_benchmark.json) |

**Reproduce latency numbers:**

```bash
python benchmarks/run_latency_benchmark.py --output benchmarks/results/latency_benchmark.json
python scripts/render_benchmark_charts.py
```

Hardware note: last run used an Ubuntu VM, Python 3.12, offline stub mode, `httpx.ASGITransport` (in-process ASGI, not a live TCP socket).

![Offline stub latency chart from committed JSON](assets/latency_overhead_chart.png)

## How RouteVault compares (honest)

| | RouteVault | [LiteLLM](https://github.com/BerriAI/litellm) proxy | [OpenRouter](https://openrouter.ai/) hosted API | Direct provider SDK |
| --- | --- | --- | --- | --- |
| Keys stay on your machine by default | Yes (encrypted vault + gate) | Depends on deployment | No (hosted) | Yes |
| Per-model local spend caps + audit SQLite | Built-in | Custom wiring | Dashboard only | None |
| Egress gate before key release | Built-in | Not core | N/A | N/A |
| Offline / mock CI path | `--stub` + dry-run | Varies | No | Varies |
| Maturity / ecosystem | Early MVP (0.1.0) | Large community | Production hosted | Vendor-native |

RouteVault optimizes for **local guardrails** and auditability, not maximum provider coverage on day one.

## Roadmap

See [ROADMAP.md](ROADMAP.md) and open [enhancement issues](https://github.com/jian-hong/routevault/issues?q=is%3Aissue+is%3Aopen+label%3Aenhancement).

Good starting points (label **`good first issue`** when filed):

- Public pricing JSON loader for `CostEstimator`
- Documentation hardening checklist
- Extra unit tests for adapter error mapping

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), and [SECURITY.md](SECURITY.md).

```bash
pip install -e ".[dev]"
ruff check src tests scripts benchmarks
ruff format --check src tests scripts benchmarks
mypy src tests
pytest --cov=routevault --cov-fail-under=80
bash scripts/smoke_readme_quickstart.sh
```

**Help wanted:** adapter streaming, observability (`/metrics`, OTEL), and deployment guides. Pick an open issue or file one with the feature template.

## License

MIT License. See [LICENSE](LICENSE).