# GitHub repository settings (manual)

RouteVault Cloud Agents cannot change GitHub repo admin settings. Suggested values:

## Description

Local-first OpenAI-compatible LLM router with encrypted keys, egress gate, per-model budgets, failover, and SQLite audit logging.

## Topics (8-12)

- `llm`
- `openai`
- `anthropic`
- `groq`
- `fastapi`
- `python`
- `api-gateway`
- `proxy`
- `budget`
- `sqlite`
- `security`
- `devtools`

## Labels to keep visible

- `good first issue` for docs, tests, and small adapters
- `help wanted` for larger roadmap items
- `enhancement` for [ROADMAP.md](../ROADMAP.md) backlog

## Branch protection (recommended)

- Require PR before merging to `main`
- Require status check: **CI / Python 3.12 (Ubuntu)** (and 3.11 if desired)
- Require linear history (optional)