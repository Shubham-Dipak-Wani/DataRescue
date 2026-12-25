#!/usr/bin/env bash
# Acceptance check for the compose deployment: prints secret NAMES (never values) and mounts per container,
# then attempts writes that the permission matrix forbids. Run after: docker compose up -d
set -u
for svc in console investigator repairer validator; do
  echo "== $svc"
  docker compose exec -T "$svc" python -c "import os; print('secrets present:', sorted(k for k in ('NVIDIA_API_KEY','DR_APPROVAL_SECRET','DR_ACCESS_TOKEN','DR_AGENT_TOKEN') if os.environ.get(k)))"
  docker compose exec -T "$svc" sh -c 'grep -E " /(workspaces|data) " /proc/mounts || echo "no workspace/store mount"'
done
echo "== forbidden writes (each should fail)"
docker compose exec -T investigator sh -c 'touch /workspaces/x 2>&1 | head -1'
docker compose exec -T validator    sh -c 'touch /workspaces/x 2>&1 | head -1'
docker compose exec -T repairer     sh -c 'ls /workspaces 2>&1 | head -1; touch /app/x 2>&1 | head -1'
echo "== validator has no internet (should fail)"
docker compose exec -T validator python -c "import urllib.request; urllib.request.urlopen('https://example.com', timeout=5)" 2>&1 | tail -1
