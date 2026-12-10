# Contributing to RouteVault

Maintainer: **Jian Hong (Gerald) Oo**

## Development setup

Requires Python 3.11+.

```bash
git clone https://github.com/jian-hong/routevault.git
cd routevault
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Required checks (match CI)

```bash
ruff check src tests scripts benchmarks
ruff format --check src tests scripts benchmarks
mypy src tests
PYTEST_ADDOPTS= pytest --cov=routevault --cov-report=term-missing --cov-fail-under=80 -v
bash scripts/smoke_readme_quickstart.sh
python -m build
```

## Security rules

1. Never commit real API keys, vault passphrases, or `.routevault/` artifacts.
2. Remote calls require egress gate approval before `KeyVault` decryption.
3. Every user-visible request path should record an audit row or an explicit dry-run exemption.

## README numbers policy

If you change performance or test metrics in the README, re-run:

- `python benchmarks/run_latency_benchmark.py`
- `PYTEST_ADDOPTS= python scripts/collect_repo_metrics.py`

Commit updated JSON under `benchmarks/results/` and regenerate charts if needed.

## Pull requests

Use the GitHub PR template. Link related `enhancement` or `bug` issues.

## Good first issues

Look for labels **`good first issue`** and **`help wanted`** on the [issue tracker](https://github.com/jian-hong/routevault/issues).

To seed the backlog (maintainers only, needs `gh` write access):

```bash
bash scripts/seed_github_issues.sh
```