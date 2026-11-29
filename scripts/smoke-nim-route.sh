#!/usr/bin/env bash
# Exercise real FCC translation on an isolated network with a fake NIM endpoint.
set -euo pipefail
IMAGE="${1:?image required}"
ROOT="$(cd "$(dirname "$0")" && pwd)"
NETWORK="fcc-nim-smoke-$$"
MOCK="fcc-nim-mock-$$"
GATEWAY="fcc-nim-gateway-$$"
TOKEN="0123456789abcdef0123456789abcdef"
cleanup() {
  status=$?
  if [[ $status != 0 ]]; then docker logs --tail 100 "$GATEWAY" >&2 || true; docker logs --tail 100 "$MOCK" >&2 || true; fi
  docker rm -fv "$GATEWAY" "$MOCK" >/dev/null 2>&1 || true
  docker network rm "$NETWORK" >/dev/null 2>&1 || true
}
trap cleanup EXIT
docker network create --internal "$NETWORK" >/dev/null
docker run -d --name "$MOCK" --network "$NETWORK" --network-alias mock-nim \
  --entrypoint python3 -v "$ROOT/mock-nim.py:/tmp/mock-nim.py:ro" "$IMAGE" /tmp/mock-nim.py >/dev/null
docker run -d --name "$GATEWAY" --network "$NETWORK" -v /root/.fcc \
  -e FCC_OPEN_BROWSER=false -e FCC_PROXY_TOKEN="$TOKEN" \
  -e NVIDIA_NIM_API_KEY=smoke-limiter-token \
  -e FCC_NVIDIA_NIM_BASE_URL=http://mock-nim:8000/v1 \
  -e MODEL=nvidia_nim/nvidia/nemotron-3-ultra-550b-a55b "$IMAGE" >/dev/null
ready=0
for i in $(seq 1 60); do
  if docker exec "$GATEWAY" curl -fsS http://127.0.0.1:8082/health >/dev/null 2>&1 && \
     docker exec "$GATEWAY" curl -fsS http://mock-nim:8000/health >/dev/null 2>&1; then ready=1; break; fi
  sleep 2
done
[[ "$ready" == 1 ]]
body='{"model":"nvidia_nim/nvidia/nemotron-3-ultra-550b-a55b","max_tokens":64,"messages":[{"role":"user","content":"Reply with the test marker"}],"stream":true}'
result="$(docker exec "$GATEWAY" curl -fsS --max-time 120 -H "x-api-key: $TOKEN" \
  -H 'anthropic-version: 2023-06-01' -H 'Content-Type: application/json' \
  -d "$body" http://127.0.0.1:8082/v1/messages)"
grep -Fq 'soatrix-route-ok' <<<"$result"
grep -Fq 'message_stop' <<<"$result"
body='{"model":"nvidia_nim/nvidia/nemotron-3-ultra-550b-a55b","max_tokens":128,"messages":[{"role":"user","content":"Call smoke_tool"}],"tools":[{"name":"smoke_tool","description":"Test","input_schema":{"type":"object","properties":{"value":{"type":"string"}},"required":["value"]}}],"stream":true}'
result="$(docker exec "$GATEWAY" curl -fsS --max-time 120 -H "x-api-key: $TOKEN" \
  -H 'anthropic-version: 2023-06-01' -H 'Content-Type: application/json' \
  -d "$body" http://127.0.0.1:8082/v1/messages)"
grep -Fq 'smoke_tool' <<<"$result"
grep -Fq 'soatrix-tool-ok' <<<"$result"
grep -Fq 'message_stop' <<<"$result"
echo '[smoke] PASS: native NVIDIA provider route and Anthropic SSE text/tool translation'
