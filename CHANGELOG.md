# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.0] - 2026-12-10

### Added

- OpenAI-compatible `POST /v1/chat/completions` proxy with failover across OpenAI,
  Anthropic, and Groq adapters plus offline `--stub` mode.
- Passphrase-encrypted local key vault (`PBKDF2-HMAC-SHA256` + `AES-256-GCM`) and
  leave-machine egress gate (`allowlist`, `local_only`, `deny_all`).
- SQLite spend ledger with per-provider/model daily and monthly caps, soft cutover
  to cheaper models, and hard-stop enforcement.
- Request audit log (`/v1/audit`) and spend summary (`/v1/ledger/summary`).
- CLI: `serve`, `keys`, `budget`, `audit`, and `dry-run` inspection.
- Dry-run planning via `POST /v1/dry-run`, `X-RouteVault-Dry-Run: true`, and
  `routevault dry-run` (no outbound network, no key decryption).
- GitHub Actions CI (Python 3.11/3.12): Ruff, Mypy, Pytest with `>= 80%` coverage,
  README quickstart smoke test, and `python -m build`.
- Benchmark harness (`benchmarks/run_latency_benchmark.py`) and committed results
  under `benchmarks/results/`.

[0.1.0]: https://github.com/jian-hong/routevault/releases/tag/v0.1.0