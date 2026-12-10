# Contributing to RouteVault

Thank you for contributing to RouteVault. This guide covers local setup, code quality checks, and security invariants.

## Local Development Setup

Requires Python 3.11 or newer.

```bash
git clone https://github.com/jian-hong/routevault.git
cd routevault
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Quality Checks

Every pull request runs the full check suite in GitHub Actions across Python 3.11 and 3.12 on Ubuntu with zero external API keys:

```bash
ruff check src tests
mypy src tests
pytest -v
bash examples/demo_cutover.sh
```

All three static/test checks and the offline demo script must pass before merging.

## Security and Design Invariants

1. **No plaintext secrets:** Never commit real API keys, tokens, or `.routevault/` artifacts. In tests, use clearly synthetic strings (for example `rv-mock-openai-token`) that cannot collide with real provider prefixes.
2. **Gate before key decryption:** `EgressGate` authorization must execute before `KeyVault.get_key()` releases a secret for any remote HTTP call.
3. **Complete audit trail:** Every handled request (including `hard_stopped`, `gate_blocked`, and `upstream_error` outcomes) must record an `AuditRecord` with accurate `left_machine` attribution.
4. **Minimal dependencies:** Prefer Python standard library modules (`sqlite3`, `argparse`, `ipaddress`, `urllib.parse`) before adding third-party packages.

## Pull Request Workflow

1. Pick an open issue from the repository backlog or open an issue describing your proposed change.
2. Create a focused branch off `main`.
3. Add unit and/or `respx` integration tests covering the behavior change.
4. Ensure `ruff`, `mypy`, and `pytest` pass locally, then open a pull request against `main`.
