#!/usr/bin/env bash
# Deploy DataRescue to Cloud Run with one service account PER SERVICE (least privilege, matching the README permission matrix).
#   PROJECT=<id> bash scripts/bootstrap_secrets.sh    (once)
#   PROJECT=<id> bash scripts/deploy.sh
#
#   identity              Firestore      workspace bucket   secrets                                        other
#   dr-console-sa         read/write     read/write         agent token, approval secret, access token    run.invoker on the 3 agents
#   dr-investigator-sa    -              read-only          agent token, NVIDIA key
#   dr-repairer-sa        -              -                  agent token, NVIDIA key
#   dr-validator-sa       -              read-only          agent token
set -euo pipefail
PROJECT="${PROJECT:?set PROJECT}"; REGION="${REGION:-us-west1}"; BUCKET="${BUCKET:-${PROJECT}-datarescue-ws}"
IMAGE="${REGION}-docker.pkg.dev/${PROJECT}/datarescue/app:latest"; MODEL="${DR_MODEL:-nvidia/nemotron-3-ultra-550b-a55b}"
gcloud config set project "$PROJECT" >/dev/null

# 0. refuse to deploy references to secrets that have no value yet
missing=0
for s in dr-nvidia-api-key dr-agent-token dr-approval-secret dr-access-token; do
  if [ -z "$(gcloud secrets versions list "$s" --filter=state:ENABLED --limit=1 --format='value(name)' 2>/dev/null)" ]; then
    echo "MISSING secret version: $s"; missing=1; fi
done
[ "$missing" = 0 ] || { echo "Run: NVIDIA_API_KEY=... PROJECT=$PROJECT bash scripts/bootstrap_secrets.sh"; exit 1; }

gcloud services enable run.googleapis.com firestore.googleapis.com storage.googleapis.com secretmanager.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com >/dev/null
gcloud firestore databases create --location="$REGION" >/dev/null 2>&1 || echo "firestore: exists"
gcloud storage buckets create "gs://${BUCKET}" --location="$REGION" --uniform-bucket-level-access >/dev/null 2>&1 || echo "bucket: exists"
gcloud storage buckets update "gs://${BUCKET}" --versioning >/dev/null

sa() { echo "dr-$1-sa@${PROJECT}.iam.gserviceaccount.com"; }
for r in console investigator repairer validator; do gcloud iam service-accounts create "dr-$r-sa" >/dev/null 2>&1 || true; done
gcloud projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$(sa console)" --role=roles/datastore.user --condition=None >/dev/null
gcloud storage buckets add-iam-policy-binding "gs://${BUCKET}" --member="serviceAccount:$(sa console)" --role=roles/storage.objectAdmin >/dev/null
for r in investigator validator; do
  gcloud storage buckets add-iam-policy-binding "gs://${BUCKET}" --member="serviceAccount:$(sa $r)" --role=roles/storage.objectViewer >/dev/null
done
grant() { gcloud secrets add-iam-policy-binding "$1" --member="serviceAccount:$(sa $2)" --role=roles/secretmanager.secretAccessor >/dev/null; }
for r in console investigator repairer validator; do grant dr-agent-token "$r"; done
grant dr-approval-secret console; grant dr-access-token console
grant dr-nvidia-api-key investigator; grant dr-nvidia-api-key repairer

gcloud artifacts repositories create datarescue --repository-format=docker --location="$REGION" >/dev/null 2>&1 || true
gcloud builds submit --tag "$IMAGE" . >/dev/null

agent() {  # role, secrets, extra env
  gcloud run deploy "dr-$1" --image "$IMAGE" --region "$REGION" --service-account "$(sa $1)" --no-allow-unauthenticated \
    --memory 1Gi --cpu 1 --timeout 3600 --max-instances 2 --concurrency 1 \
    --set-env-vars "DR_ROLE=$1,DR_MODEL=${MODEL},DR_WORKSPACE_BUCKET=${BUCKET}$3" --set-secrets "$2" >/dev/null
  local url; url=$(gcloud run services describe "dr-$1" --region "$REGION" --format='value(status.url)')
  gcloud run services update "dr-$1" --region "$REGION" --update-env-vars "DR_PUBLIC_URL=${url}/" >/dev/null
  gcloud run services add-iam-policy-binding "dr-$1" --region "$REGION" --member="serviceAccount:$(sa console)" --role=roles/run.invoker >/dev/null
  echo "$url"
}
INV=$(agent investigator "DR_AGENT_TOKEN=dr-agent-token:latest,NVIDIA_API_KEY=dr-nvidia-api-key:latest" "")
REP=$(agent repairer "DR_AGENT_TOKEN=dr-agent-token:latest,NVIDIA_API_KEY=dr-nvidia-api-key:latest" "")
VAL=$(agent validator "DR_AGENT_TOKEN=dr-agent-token:latest" "")
# The Repairer never reads the bucket; DR_WORKSPACE_BUCKET is harmless there because its identity has no storage role.

# Console: CPU always allocated (it runs incidents in background threads after responding); single instance = single writer,
# plus leases in Firestore for every incident and workspace transition.
gcloud run deploy dr-console --image "$IMAGE" --region "$REGION" --service-account "$(sa console)" --allow-unauthenticated \
  --memory 1Gi --cpu 1 --timeout 3600 --max-instances 1 --no-cpu-throttling \
  --set-env-vars "DR_ROLE=console,DR_DEMO=1,DR_USE_ID_TOKEN=1,DR_STORE=firestore,DR_FIRESTORE_PROJECT=${PROJECT},DR_WORKSPACE_BUCKET=${BUCKET},DR_INVESTIGATOR_URL=${INV}/,DR_REPAIRER_URL=${REP}/,DR_VALIDATOR_URL=${VAL}/" \
  --set-secrets "DR_AGENT_TOKEN=dr-agent-token:latest,DR_APPROVAL_SECRET=dr-approval-secret:latest,DR_ACCESS_TOKEN=dr-access-token:latest" >/dev/null
echo "console: $(gcloud run services describe dr-console --region "$REGION" --format='value(status.url)')/?token=<dr-access-token>"
echo "verify identities: gcloud run services list --format='table(metadata.name,spec.template.spec.serviceAccountName)'"
