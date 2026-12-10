#!/usr/bin/env bash
# Create ROADMAP backlog issues (requires gh auth with issues:write).
set -euo pipefail

REPO="${REPO:-jian-hong/routevault}"

issues=(
  "Anthropic Messages adapter with streaming|Add SSE stream=true translation between Anthropic /v1/messages and OpenAI chat.completion.chunk payloads with token accounting."
  "Azure OpenAI and OpenRouter adapters|Support Azure deployment URLs and OpenRouter headers under egress host allowlists."
  "Cost estimator accuracy table from public pricing JSON|Load validated versioned pricing JSON instead of static rate tables."
  "Prometheus metrics endpoint|Expose /metrics for spend, tokens, failover attempts, and gate denials."
  "Soft budget: degrade to cheaper model before hard stop|Multi-tier degradation policies with capability matching."
  "Web UI for spend dashboard (htmx or Streamlit)|Localhost dashboard for spend burn and audit filters."
  "OTEL traces|OpenTelemetry spans without logging secrets."
  "Rate-limit aware retry with Retry-After|Bounded jitter honoring upstream Retry-After headers."
  "Multi-tenant API keys (per-app budgets)|Virtual client tokens with isolated caps and audit tags."
  "Docker Compose with a sample app|Compose stack with persistent volumes and sample client."
  "Helm chart sketch|Minimal chart with Secret mounts and NetworkPolicy defaults."
  "Dry-run mode that never leaves the machine|Shipped in 0.1.0: extend with richer policy simulation and docs."
  "Plugin interface for custom cost models|Entry-point plugins for tokenizers and fee schedules."
  "Benchmark: latency overhead vs direct call|Extend benchmarks/run_latency_benchmark.py with live uvicorn socket samples."
  "Docs: production hardening checklist|Passphrase rotation, permissions, loopback bind, TLS reverse proxy, SQLite backups."
)

for item in "${issues[@]}"; do
  IFS="|" read -r title body <<< "$item"
  gh issue create --repo "$REPO" --label enhancement --title "$title" --body "$body"
done