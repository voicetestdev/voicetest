#!/usr/bin/env bash
# Start the local LiveKit + STT/TTS stack (the same services live calls use,
# and that the live-call integration tests run against).
#
# Usable locally and in CI. Brings up the services defined in
# voicetest/compose/docker-compose.yml and waits until each is reachable:
#   - livekit  ws://localhost:7880  (LiveKit dev server)
#   - whisper  http://localhost:8001 (faster-whisper STT, OpenAI-compatible)
#   - kokoro   http://localhost:8002 (Kokoro TTS, OpenAI-compatible)
#   - llama    http://localhost:8003  (llama.cpp llama-server, OpenAI-compatible, for
#                                       tests that need a real model; LLAMA_MODEL picks
#                                       the Hugging Face GGUF, default Qwen2.5 0.5B)
#
# Usage:
#   scripts/services.sh up               # start and wait for all services (default)
#   scripts/services.sh up llama         # start and wait for a subset only
#   scripts/services.sh down             # stop and remove
set -euo pipefail

COMPOSE_FILE="voicetest/compose/docker-compose.yml"
SERVICES=(livekit whisper kokoro llama)
ACTION="${1:-up}"

port_for() {
  case "$1" in
    livekit) echo 7880 ;;
    whisper) echo 8001 ;;
    kokoro) echo 8002 ;;
    llama) echo 8003 ;;
    *) echo "" ;;
  esac
}

wait_for_port() {
  local name="$1" port="$2" timeout="${3:-180}" elapsed=0
  echo "waiting for ${name} on :${port} ..."
  while ! (exec 3<>"/dev/tcp/localhost/${port}") 2>/dev/null; do
    sleep 2
    elapsed=$((elapsed + 2))
    if [ "${elapsed}" -ge "${timeout}" ]; then
      echo "ERROR: ${name} not reachable on :${port} after ${timeout}s" >&2
      docker compose -f "${COMPOSE_FILE}" logs "${name}" >&2 || true
      return 1
    fi
  done
  echo "${name} is up on :${port}"
}

case "${ACTION}" in
  up)
    # Bring up all services by default, or only the ones named after 'up'.
    requested=("${@:2}")
    if [ "${#requested[@]}" -eq 0 ]; then
      requested=("${SERVICES[@]}")
    fi
    # Tolerate a pre-existing stack already bound to these ports (local dev):
    # readiness is confirmed by the port waits below, not by this command.
    docker compose -f "${COMPOSE_FILE}" up -d "${requested[@]}" \
      || echo "compose up returned non-zero; verifying readiness of existing services..."
    for svc in "${requested[@]}"; do
      wait_for_port "${svc}" "$(port_for "${svc}")"
      if [ "${svc}" = "llama" ]; then
        # The port opens before the model has downloaded and loaded; /health
        # returns 200 only once llama-server can answer requests.
        echo "waiting for llama-server to load its model ..."
        elapsed=0
        until curl -sf "http://localhost:8003/health" >/dev/null; do
          sleep 5
          elapsed=$((elapsed + 5))
          if [ "${elapsed}" -ge 900 ]; then
            echo "ERROR: llama-server did not load its model after 900s" >&2
            docker compose -f "${COMPOSE_FILE}" logs llama >&2 || true
            exit 1
          fi
        done
        echo "llama-server is ready"
      fi
    done
    echo "requested test services ready"
    ;;
  down)
    docker compose -f "${COMPOSE_FILE}" down -v
    ;;
  *)
    echo "usage: $0 [up|down] [service...]" >&2
    exit 1
    ;;
esac
