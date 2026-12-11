#!/usr/bin/env bash
# One-time Google Cloud set-up for DIA, then the every-minute trigger. Run it in Cloud Shell (or any shell
# with gcloud signed in), from the backend folder:
#
#   bash gcp/setup.sh            # APIs, Artifact Registry, service accounts and roles, secrets, network
#   bash gcp/setup.sh trigger    # after the backend is deployed: Workflows + Cloud Scheduler (every minute)
#
# Settings come from the environment: PROJECT_ID (default: the gcloud project), REGION (us-central1),
# SUBNET (default). Running it again is safe: existing resources are kept.
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null)}"
REGION="${REGION:-us-central1}"
SUBNET="${SUBNET:-default}"
REPOSITORY=dia
[[ -n "$PROJECT_ID" ]] || { echo "Set PROJECT_ID or run: gcloud config set project PROJECT_ID" >&2; exit 1; }

step() { echo; echo "== $*"; }
member() { echo "serviceAccount:$1@$PROJECT_ID.iam.gserviceaccount.com"; }
grant() {
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member "$(member "$1")" --role "$2" \
    --condition=None --quiet >/dev/null
}

if [[ "${1:-}" == "trigger" ]]; then
  step "Workflows: dia-run calls the backend's run endpoint, with retries"
  BACKEND_URL="$(gcloud run services describe dia-backend --region "$REGION" --project "$PROJECT_ID" \
    --format 'value(status.url)')"
  [[ -n "$BACKEND_URL" ]] || { echo "Deploy the backend first (gcp/cloudbuild.yaml)." >&2; exit 1; }
  gcloud workflows deploy dia-run --location "$REGION" --source gcp/workflow.yaml \
    --service-account "dia-workflow@$PROJECT_ID.iam.gserviceaccount.com" \
    --set-env-vars "DIA_BACKEND_URL=$BACKEND_URL" --project "$PROJECT_ID"
  gcloud run services add-iam-policy-binding dia-backend --region "$REGION" \
    --member "$(member dia-workflow)" --role roles/run.invoker --project "$PROJECT_ID" --quiet >/dev/null

  step "Cloud Scheduler: start dia-run every minute"
  URI="https://workflowexecutions.googleapis.com/v1/projects/$PROJECT_ID/locations/$REGION/workflows/dia-run/executions"
  ACTION=create
  if gcloud scheduler jobs describe dia-every-minute --location "$REGION" --project "$PROJECT_ID" >/dev/null 2>&1; then
    ACTION=update
  fi
  gcloud scheduler jobs "$ACTION" http dia-every-minute --location "$REGION" --schedule "* * * * *" \
    --uri "$URI" --http-method POST --message-body '{}' \
    --oauth-service-account-email "dia-scheduler@$PROJECT_ID.iam.gserviceaccount.com" --project "$PROJECT_ID"
  echo
  echo "Done. Pause it with: gcloud scheduler jobs pause dia-every-minute --location $REGION"
  exit 0
fi

step "Enable the APIs"
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  secretmanager.googleapis.com workflows.googleapis.com workflowexecutions.googleapis.com \
  cloudscheduler.googleapis.com aiplatform.googleapis.com logging.googleapis.com monitoring.googleapis.com \
  compute.googleapis.com --project "$PROJECT_ID"

step "Artifact Registry repository '$REPOSITORY' for the images"
gcloud artifacts repositories describe "$REPOSITORY" --location "$REGION" --project "$PROJECT_ID" >/dev/null 2>&1 \
  || gcloud artifacts repositories create "$REPOSITORY" --repository-format=docker --location "$REGION" \
       --project "$PROJECT_ID"

step "Service accounts: one per part, each with only the roles it needs"
for sa in dia-backend dia-frontend dia-workflow dia-scheduler dia-build; do
  gcloud iam service-accounts describe "$sa@$PROJECT_ID.iam.gserviceaccount.com" --project "$PROJECT_ID" \
    >/dev/null 2>&1 || gcloud iam service-accounts create "$sa" --display-name "DIA $sa" --project "$PROJECT_ID"
done
grant dia-backend roles/aiplatform.user          # Vertex AI Gemini
grant dia-backend roles/logging.logWriter        # Cloud Logging
grant dia-backend roles/monitoring.metricWriter  # Cloud Monitoring
grant dia-frontend roles/logging.logWriter
grant dia-workflow roles/logging.logWriter
grant dia-scheduler roles/workflows.invoker      # Cloud Scheduler starts the workflow
grant dia-build roles/run.admin                  # Cloud Build deploys to Cloud Run
grant dia-build roles/artifactregistry.writer    # and pushes the images
grant dia-build roles/logging.logWriter
for sa in dia-backend dia-frontend; do
  gcloud iam service-accounts add-iam-policy-binding "$sa@$PROJECT_ID.iam.gserviceaccount.com" \
    --member "$(member dia-build)" --role roles/iam.serviceAccountUser --project "$PROJECT_ID" --quiet >/dev/null
done

step "Secret Manager: the backend's credentials (only dia-backend can read them)"
for secret in dia-snow-user dia-snow-password dia-sp-access-token; do
  gcloud secrets describe "$secret" --project "$PROJECT_ID" >/dev/null 2>&1 \
    || gcloud secrets create "$secret" --replication-policy=automatic --project "$PROJECT_ID"
  gcloud secrets add-iam-policy-binding "$secret" --member "$(member dia-backend)" \
    --role roles/secretmanager.secretAccessor --project "$PROJECT_ID" --quiet >/dev/null
done

step "Private Google Access on subnet '$SUBNET' (the frontend reaches the internal backend through the VPC)"
gcloud compute networks subnets update "$SUBNET" --region "$REGION" --enable-private-ip-google-access \
  --project "$PROJECT_ID"

cat <<EOF

Set-up done. Next steps (details in gcp/README.md):
 1. Add a value to each secret: dia-snow-user, dia-snow-password, dia-sp-access-token. For example:
      read -rs VALUE && printf '%s' "\$VALUE" | gcloud secrets versions add dia-snow-user --data-file=- --project $PROJECT_ID
 2. Deploy the backend from this folder:
      gcloud builds submit --config gcp/cloudbuild.yaml --project $PROJECT_ID \\
        --service-account=projects/$PROJECT_ID/serviceAccounts/dia-build@$PROJECT_ID.iam.gserviceaccount.com
 3. Create the every-minute trigger:  bash gcp/setup.sh trigger
 4. Deploy the frontend from the frontend folder (its README), with the backend URL.
EOF
