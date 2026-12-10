#!/usr/bin/env bash
# Mirrors the README "60-second quickstart" block exactly (offline, no API keys).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH="${ROOT}/.venv/bin:${PATH}"
RV_HOME="$(mktemp -d -t routevault-smoke-XXXXXX)"
export ROUTEVAULT_HOME="${RV_HOME}"
PORT=18080
SERVER_PID=""

cleanup() {
  if [[ -n "${SERVER_PID}" ]] && kill -0 "${SERVER_PID}" 2>/dev/null; then
    kill "${SERVER_PID}" 2>/dev/null || true
    wait "${SERVER_PID}" 2>/dev/null || true
  fi
  rm -rf "${RV_HOME}"
}
trap cleanup EXIT

routevault budget set \
  --provider openai \
  --model gpt-4o \
  --daily 0.0005 \
  --soft-ratio 0.5 \
  --fallback-model groq/llama-3.1-8b-instant

routevault serve --stub --port "${PORT}" >/dev/null 2>&1 &
SERVER_PID=$!

for _ in $(seq 1 50); do
  if curl -fsS "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done

curl -fsS "http://127.0.0.1:${PORT}/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "openai/gpt-4o",
    "messages": [{"role": "user", "content": "Summarize service health."}],
    "max_tokens": 40
  }' >/dev/null

routevault budget status | grep -q "Daily spend:"
routevault audit --limit 10 | grep -q "openai/gpt-4o"
echo "smoke_readme_quickstart: OK"