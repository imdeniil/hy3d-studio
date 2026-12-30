#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

PYTHON="${HY3D_STUDIO_PYTHON:-python3}"
HOST="${HY3D_HOST:-127.0.0.1}"
PORT="${HY3D_PORT:-7860}"

# Run exactly one process: job queues and job state live in memory.
exec "$PYTHON" -m uvicorn app:app --host "$HOST" --port "$PORT"
