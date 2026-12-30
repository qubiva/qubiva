#!/usr/bin/env bash
# Starts the Qubiva demo; safe to run on create and on every resume.
# Always on the current release: the images are pulled (with retries) before starting, and if
# that fails the demo still starts from what is cached, but says so plainly at the end.
set -u
cd "$(dirname "$0")/.."

echo "Waiting for Docker to start..."
for i in $(seq 1 90); do docker info >/dev/null 2>&1 && break; sleep 2; done
if ! docker info >/dev/null 2>&1; then
  echo "ERROR: Docker did not start. Run 'Codespaces: Rebuild Container'."
  exit 1
fi

echo "Getting the current Qubiva release..."
pulled=0
for attempt in 1 2 3; do
  if docker compose pull; then pulled=1; break; fi
  [ "$attempt" = 3 ] && break
  echo "Pulling the images failed (attempt $attempt of 3); retrying in 10 seconds..."
  sleep 10
done

echo "Starting Qubiva demo..."
if [ "$pulled" = 1 ]; then
  docker compose up -d --remove-orphans
else
  # GHCR could not be reached: start from the images already here, rather than not at all
  docker compose up -d --remove-orphans --pull never
fi

running=$(docker image inspect ghcr.io/qubiva/qubiva:latest --format '{{.Id}}' 2>/dev/null | cut -c8-19)
for i in $(seq 1 90); do
  if curl -sf http://localhost/api/health >/dev/null 2>&1; then
    printf '\n  Qubiva is ready!\n  Login: admin@qubiva.local / Demo@2026\n\n'
    if [ "$pulled" != 1 ]; then
      printf '  NOTE: the current release could not be downloaded, so this is an older copy\n'
      printf '  (image %s). To update: docker compose pull && docker compose up -d\n\n' "${running:-unknown}"
    fi
    exit 0
  fi
  sleep 2
done

echo "ERROR: Qubiva did not become healthy in 3 minutes. Diagnostics:"
docker compose ps -a
docker compose logs --tail 40 qubiva demo-seed mongodb
exit 1
