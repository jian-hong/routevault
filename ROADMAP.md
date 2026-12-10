# RouteVault Roadmap

RouteVault's MVP provides a local-first OpenAI-compatible `/v1/chat/completions` proxy with AES-256-GCM key storage, an outbound leave-machine gate, per-model SQLite spend caps, error-class failover, and request auditing.

Planned follow-up milestones (tracked in GitHub Issues):

## Adapters and Protocol Support
1. **Anthropic Messages adapter with streaming** - Server-Sent Events (`stream=true`) translation between Anthropic `/v1/messages` delta events and OpenAI chat completion chunks, preserving token accounting.
2. **Azure OpenAI and OpenRouter adapters** - Support Azure deployment-scoped URLs/headers and OpenRouter model routing headers under canonical host egress rules.

## Cost Accounting and Budget Policies
3. **Cost estimator accuracy table from public pricing JSON** - Load and validate versioned pricing tables from a structured JSON catalog with cached context and reasoning-token fields.
4. **Soft budget: degrade to cheaper model before hard stop** - Policy-based multi-tier degradation chains with capability matching (context length, JSON mode, tool support).
5. **Multi-tenant API keys (per-app budgets)** - Issue local virtual client tokens so separate local apps or agents get isolated daily/monthly caps and audit tags.
6. **Plugin interface for custom cost models** - Entry-point hook allowing custom tokenizers, per-request fixed fees, or enterprise discount schedules.

## Reliability and Safety Modes
7. **Rate-limit aware retry with Retry-After** - Respect upstream `Retry-After` and `x-ratelimit-reset-*` headers with bounded jitter before or alongside provider failover.
8. **"Dry-run" mode that never leaves the machine** - Inspect resolved provider routes, gate decisions, and upper-bound cost estimates for real payloads without decrypting keys or opening sockets.

## Observability and UI
9. **Prometheus metrics endpoint** - Expose `/metrics` counters and histograms for spend USD, token throughput, failover counts, and gate denials.
10. **Web UI for spend dashboard (htmx or Streamlit)** - Lightweight localhost dashboard showing daily/monthly burn charts, active caps, and recent audit rows.
11. **OTEL traces** - OpenTelemetry spans per proxy request and upstream attempt with model, cost, and failover attributes (never key material).

## Deployment, Benchmarks, and Hardening
12. **Docker Compose with a sample app** - Local container stack pairing RouteVault with a sample client service and persistent volume permissions.
13. **Helm chart sketch** - Minimal Kubernetes deployment manifest for team-local gateway setups with mounted secret volumes and NetworkPolicy defaults.
14. **Benchmark: latency overhead vs direct call** - Reproducible benchmark harness measuring p50/p95/p99 proxy overhead against local mock upstreams.
15. **Docs: production hardening checklist** - Operational guide covering passphrase rotation, filesystem permissions, loopback binding, reverse proxies, and SQLite backup.
