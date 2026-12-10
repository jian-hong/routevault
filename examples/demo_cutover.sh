#!/usr/bin/env bash
set -euo pipefail

RV_BIN="${RV_BIN:-routevault}"
DEMO_HOME="$(mktemp -d -t routevault-demo-XXXXXX)"
PORT="${PORT:-18080}"

cleanup() {
  if [[ -n "${SERVER_PID:-}" ]] && kill -0 "${SERVER_PID}" 2>/dev/null; then
    kill "${SERVER_PID}" 2>/dev/null || true
    wait "${SERVER_PID}" 2>/dev/null || true
  fi
  rm -rf "${DEMO_HOME}"
}
trap cleanup EXIT

echo "$ routevault budget set --provider openai --model gpt-4o --daily 0.0005 --soft-ratio 0.5 --fallback-model groq/llama-3.1-8b-instant"
"${RV_BIN}" --home "${DEMO_HOME}" budget set \
  --provider openai \
  --model gpt-4o \
  --daily 0.0005 \
  --soft-ratio 0.5 \
  --fallback-model groq/llama-3.1-8b-instant

"${RV_BIN}" --home "${DEMO_HOME}" serve --stub --port "${PORT}" >/dev/null 2>&1 &
SERVER_PID=$!

for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done

echo ""
echo "$ curl -sD - http://127.0.0.1:${PORT}/v1/chat/completions -d '{\"model\":\"openai/gpt-4o\",\"messages\":[{\"role\":\"user\",\"content\":\"Summarize service health.\"}]}'"
RESP_1="$(curl -fsSi -X POST "http://127.0.0.1:${PORT}/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -d '{"model":"openai/gpt-4o","messages":[{"role":"user","content":"Summarize service health."}],"max_tokens":40}')"
printf "%s\n" "${RESP_1}" | grep -E "^(HTTP/|x-routevault-)" || true
printf "%s\n" "${RESP_1}" | tail -n 1

echo ""
echo "$ curl -sD - http://127.0.0.1:${PORT}/v1/chat/completions -d '{\"model\":\"openai/gpt-4o\",\"messages\":[{\"role\":\"user\",\"content\":\"Run second check after soft cap.\"}]}'"
RESP_2="$(curl -fsSi -X POST "http://127.0.0.1:${PORT}/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -d '{"model":"openai/gpt-4o","messages":[{"role":"user","content":"Run second check after soft cap."}],"max_tokens":40}')"
printf "%s\n" "${RESP_2}" | grep -E "^(HTTP/|x-routevault-)" || true
printf "%s\n" "${RESP_2}" | tail -n 1

echo ""
echo "$ routevault budget status"
"${RV_BIN}" --home "${DEMO_HOME}" budget status

echo ""
echo "$ routevault audit --limit 5"
"${RV_BIN}" --home "${DEMO_HOME}" audit --limit 5
