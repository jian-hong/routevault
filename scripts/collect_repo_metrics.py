#!/usr/bin/env python3
"""Collect test and coverage metrics for README verification."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    pytest_env = {**os.environ, "PYTEST_ADDOPTS": ""}
    out = root / "benchmarks" / "results" / "repo_metrics.json"
    out.parent.mkdir(parents=True, exist_ok=True)

    collected = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
        env=pytest_env,
    )
    test_count = 0
    for line in collected.stdout.splitlines():
        if line.startswith("tests/") and ":" in line:
            test_count += int(line.rsplit(":", 1)[-1].strip())

    cov = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--cov=routevault",
            "--cov-report=json",
            "--cov-fail-under=80",
            "-q",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
        env=pytest_env,
    )
    coverage_pct = None
    cov_json = root / "coverage.json"
    if cov_json.is_file():
        data = json.loads(cov_json.read_text(encoding="utf-8"))
        coverage_pct = round(float(data["totals"]["percent_covered"]), 2)
        cov_json.unlink(missing_ok=True)

    payload = {
        "recorded_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "environment_note": "Local/CI run via scripts/collect_repo_metrics.py",
        "test_count": test_count,
        "coverage_percent": coverage_pct,
        "pytest_exit_code": cov.returncode,
        "command_tests": "pytest --collect-only -q",
        "command_coverage": "pytest --cov=routevault --cov-fail-under=80 -q",
    }
    out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, indent=2))
    return cov.returncode


if __name__ == "__main__":
    raise SystemExit(main())
