# Benchmarks and verified metrics

RouteVault README numbers must trace to files in `benchmarks/results/`.

## Latency (offline stub proxy overhead)

Measures in-process stub adapter calls vs FastAPI `/v1/chat/completions` via `httpx.ASGITransport` (no live TCP listener).

```bash
python benchmarks/run_latency_benchmark.py \
  --iterations 150 \
  --warmup 15 \
  --output benchmarks/results/latency_benchmark.json

python scripts/render_benchmark_charts.py
```

Output: `benchmarks/results/latency_benchmark.json`, chart `assets/latency_overhead_chart.png`.

## Test count and coverage

```bash
PYTEST_ADDOPTS= python scripts/collect_repo_metrics.py
```

Output: `benchmarks/results/repo_metrics.json` with `test_count` and `coverage_percent`.

## Terminal demo GIF

Recorded with [VHS](https://github.com/charmbracelet/vhs) from a real script run:

```bash
vhs benchmarks/tapes/quickstart.tape
```

The tape executes `RV_BIN=.venv/bin/routevault bash examples/demo_cutover.sh` and writes `assets/demo.gif`.