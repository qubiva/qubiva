#!/usr/bin/env bash
# Starts the Qubiva demo; safe to run on create and on every resume.
set -u
cd "$(dirname "$0")/.."

echo "Waiting for Docker to start..."
for i in $(seq 1 90); do docker info >/dev/null 2>&1 && break; sleep 2; done
if ! docker info >/dev/null 2>&1; then
  echo "ERROR: Docker did not start. Run 'Codespaces: Rebuild Container'."
  exit 1
fi

echo "Pulling latest demo images..."
docker compose pull --quiet || echo "WARN: pull failed, using cached images"

echo "Starting Qubiva demo..."
docker compose up -d

for i in $(seq 1 90); do
  if curl -sf http://localhost/api/health >/dev/null 2>&1; then
    printf '\n  Qubiva is ready!\n  Login: admin@qubiva.local / Demo@2026\n\n'
    exit 0
  fi
  sleep 2
done

echo "ERROR: Qubiva did not become healthy in 3 minutes. Diagnostics:"
docker compose ps -a
docker compose logs --tail 40 qubiva demo-seed mongodb
exit 1
