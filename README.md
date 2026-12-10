# routevault

[![CI](https://github.com/jian-hong/routevault/actions/workflows/ci.yml/badge.svg)](https://github.com/jian-hong/routevault/actions/workflows/ci.yml)

A local-first LLM provider router with per-model budgets, failover, and a leave-machine gate for API keys.

![RouteVault spend ledger and budget cutover demo](assets/demo.gif)

## Why RouteVault

Point any OpenAI-compatible SDK or `curl` client at `http://127.0.0.1:8000/v1/chat/completions` and get four local guardrails before a single packet leaves your machine:

- **Encrypted local key vault:** Provider keys stay encrypted at rest (`PBKDF2-HMAC-SHA256` + `AES-256-GCM`, `0600` file permissions) under `~/.routevault/vault.enc.json`.
- **Leave-machine egress gate:** Keys are never decrypted or attached unless the outbound destination passes the active gate (`allowlist` bound to canonical HTTPS hosts `api.openai.com`, `api.anthropic.com`, and `api.groq.com`, `local_only`, or `deny_all`).
- **Per-model SQLite spend caps:** Track daily and monthly USD spend per provider and model with configurable soft cutover to a cheaper model and strict hard stops (`HTTP 429`).
- **Ordered error-class failover and audit log:** Automatically fail over across OpenAI, Anthropic, and Groq on timeouts, transport errors, `429` rate limits, and `5xx` upstream errors while rejecting non-retryable `400` payload errors immediately. Every request writes an SQLite audit record (`model`, `tokens`, `cost_usd`, `left_machine`, `status`, `failover_attempts`).

## Install

Requires **Python 3.11+**.

```bash
git clone https://github.com/jian-hong/routevault.git
cd routevault
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

For development and running tests:

```bash
pip install -e ".[dev]"
```

## Quickstart

### 1. Instant Offline Quickstart (No API Keys Required)

Run RouteVault in `--stub` mode to verify routing, SQLite spend tracking, soft-budget model cutover, and audit logs completely offline (`left_machine=false`):

```bash
# Configure a $0.0005 daily cap on openai/gpt-4o with 50% soft cutover to groq/llama-3.1-8b-instant
routevault budget set \
  --provider openai \
  --model gpt-4o \
  --daily 0.0005 \
  --soft-ratio 0.5 \
  --fallback-model groq/llama-3.1-8b-instant

# Start the local proxy in offline stub mode
routevault serve --stub --port 8000
```

In another terminal, send chat completion requests:

```bash
curl -i http://127.0.0.1:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "openai/gpt-4o",
    "messages": [{"role": "user", "content": "Summarize service health."}],
    "max_tokens": 40
  }'
```

Inspect live spend and the local audit log:

```bash
routevault budget status
routevault audit --limit 10
```

### 2. Live Provider Routing (OpenAI, Anthropic, Groq)

Store provider keys in the local passphrase-encrypted vault (keys are read via hidden prompt or `--stdin`):

```bash
export ROUTEVAULT_PASSPHRASE="replace-with-your-local-passphrase"

routevault keys add openai
routevault keys add anthropic
routevault keys add groq

# Set provider and global spend caps
routevault budget set --provider openai --model gpt-4o --daily 2.00 --monthly 30.00 \
  --soft-ratio 0.8 --fallback-model groq/llama-3.1-8b-instant
routevault budget set --provider "*" --model "*" --daily 5.00 --monthly 75.00

# Start proxy with an ordered failover chain and explicit provider egress allowlist
routevault serve \
  --host 127.0.0.1 \
  --port 8000 \
  --gate allowlist \
  --allow-providers openai,anthropic,groq \
  --chain openai/gpt-4o,anthropic/claude-3-5-sonnet-latest,groq/llama-3.3-70b-versatile \
  --timeout 15
```

Use any OpenAI SDK client against `http://127.0.0.1:8000/v1`:

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key="local-routevault")
resp = client.chat.completions.create(
    model="default",
    messages=[{"role": "user", "content": "Give three tips for resilient API routing."}],
)
print(resp.choices[0].message.content)
```

To lock the proxy down so no key or request can ever leave `localhost`:

```bash
routevault serve --gate local_only
```

## Demo

### Reproducible Terminal Demo

Run the self-contained cutover script (starts a temporary local instance, sends two `curl` calls across the soft-cap boundary, and prints the spend ledger and audit log):

```bash
bash examples/demo_cutover.sh
```

### Google Colab Notebook (Groq Free Tier)

Open [`notebooks/routevault_groq_quickstart.ipynb`](notebooks/routevault_groq_quickstart.ipynb) in Google Colab or Jupyter to run the proxy against Groq's free tier (`llama-3.3-70b-versatile` -> `llama-3.1-8b-instant`), with automatic fallback to `--stub` mode when no API key is supplied.

## CLI Reference

| Command | Description |
| --- | --- |
| `routevault serve` | Start the FastAPI `/v1/chat/completions` proxy (`--gate`, `--allow-providers`, `--chain`, `--timeout`, `--stub`) |
| `routevault keys add <provider>` | Encrypt and store an API key in `vault.enc.json` |
| `routevault keys list` | List provider names stored in the encrypted vault |
| `routevault keys remove <provider>` | Delete a provider key from the encrypted vault |
| `routevault budget set` | Upsert daily/monthly USD caps (`--provider`, `--model`, `--daily`, `--monthly`, `--soft-ratio`, `--fallback-model`) |
| `routevault budget status` | Display current UTC daily/monthly spend and active caps (`--json` supported) |
| `routevault audit` | Inspect recent request audit entries including `tokens`, `cost_usd`, and `egress=local|remote` |

## HTTP Endpoints and Telemetry Headers

- `POST /v1/chat/completions` - OpenAI-compatible chat completions endpoint
- `GET /v1/models` - List built-in supported `provider/model` identifiers
- `GET /v1/ledger/summary` - Current UTC daily/monthly spend breakdown and active caps
- `GET /v1/audit?limit=20` - Recent audit log entries
- `GET /health` - Health, version, and active egress gate mode

Successful completion responses include transparent routing headers:

- `X-RouteVault-Provider`: Resolved upstream provider (`openai`, `anthropic`, `groq`, `local`)
- `X-RouteVault-Model`: Resolved model identifier
- `X-RouteVault-Cost-USD`: Estimated USD cost from observed prompt and completion tokens
- `X-RouteVault-Left-Machine`: `true` if sent to a remote host, `false` if handled on loopback/stub
- `X-RouteVault-Failover-Attempts`: Number of retryable upstream failures recovered via failover
- `X-RouteVault-Budget-Status`: `ok` or `soft_stop`
- `X-RouteVault-Cutover`: `true` when soft-budget cutover switched to a cheaper fallback model

## Tests and Static Analysis

```bash
ruff check src tests
mypy src tests
pytest -v
```

## Roadmap and Contributing

See [ROADMAP.md](ROADMAP.md) for planned adapters and features, and [CONTRIBUTING.md](CONTRIBUTING.md) for development guidelines.

## License

MIT License. See [LICENSE](LICENSE).
