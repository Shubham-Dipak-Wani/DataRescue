#!/usr/bin/env bash
# One-time: create the four secrets and add a first version to each. Values are never printed.
#   NVIDIA_API_KEY=... PROJECT=<id> bash scripts/bootstrap_secrets.sh
# DR_AGENT_TOKEN / DR_APPROVAL_SECRET / DR_ACCESS_TOKEN are generated randomly unless already set in the environment.
set -euo pipefail
PROJECT="${PROJECT:?set PROJECT}"; gcloud config set project "$PROJECT" >/dev/null
: "${NVIDIA_API_KEY:?export NVIDIA_API_KEY first (it is read from the environment, not printed)}"
gen() { openssl rand -hex "$1"; }
put() {  # name, value-from-stdin
  gcloud secrets describe "$1" >/dev/null 2>&1 || gcloud secrets create "$1" --replication-policy=automatic >/dev/null
  if [ -n "$(gcloud secrets versions list "$1" --filter=state:ENABLED --limit=1 --format='value(name)')" ] && [ "${ROTATE:-0}" != 1 ]; then
    echo "$1: already has a version (set ROTATE=1 to add a new one)"; cat >/dev/null; return; fi
  gcloud secrets versions add "$1" --data-file=- >/dev/null && echo "$1: version added"
}
printf '%s' "$NVIDIA_API_KEY"                     | put dr-nvidia-api-key
printf '%s' "${DR_AGENT_TOKEN:-$(gen 24)}"        | put dr-agent-token
printf '%s' "${DR_APPROVAL_SECRET:-$(gen 32)}"    | put dr-approval-secret
printf '%s' "${DR_ACCESS_TOKEN:-$(gen 16)}"       | put dr-access-token
echo "console access token: gcloud secrets versions access latest --secret dr-access-token   (run it yourself; not printed here)"
