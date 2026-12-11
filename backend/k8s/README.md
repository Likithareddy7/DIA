# DIA on Google Cloud (GKE)

DIA runs on GKE (Kubernetes). This folder has the Kubernetes files for the backend; the dashboard's are in the
frontend repository (`k8s/`). The DevOps team may deploy them with their own pipeline and Helm charts: the
files here show what DIA needs. Every project value is a `<...>` placeholder (table below).

| Zone in the design | Google Cloud tool | In DIA |
|---|---|---|
| Ingestion + orchestration | GKE CronJob, every minute | `cronjob.yaml`: calls `POST /api/pipeline/run`, retries 3 times with a wait; never two runs at once |
| Processing | GKE (Deployment + Service) | `deployment.yaml`, `service.yaml`: the backend, reachable only inside the cluster |
| AI / GenAI | Vertex AI Gemini (Flash-class) | `ai.provider: vertex`; the pod signs in as the Google service account through Workload Identity, no API key |
| Database | Cloud SQL for PostgreSQL | All mails, history, sent emails and the email audit trail; reached through the Cloud SQL Auth Proxy sidecar |
| Shared services | Secret Manager | Database URL, ServiceNow user and password, SharePoint token, given to the pod as a Kubernetes Secret |
| Shared services | Cloud Logging and Monitoring | GKE sends the pods' logs and metrics automatically; DIA writes one JSON line per log with a severity, no order data |
| Human review | GKE (frontend Deployment) behind the team's Gateway | The dashboard; its nginx forwards `/api` to `http://dia-backend` |
| Images | Artifact Registry | `dia-backend` and `dia-frontend`, built from each repository's `Dockerfile` |

## How one run works (the workflow)

1. **CronJob `dia-run`** starts every minute and calls the backend: `POST http://dia-backend/api/pipeline/run`.
   If the backend is busy or down it retries (3 times, 10 seconds apart). Running twice is safe: DIA skips mails
   it already stored.
2. **Backend** runs the same steps as the dashboard's Run now:
   1. Fetch the new Lumen emails and skip duplicates.
   2. Find the template and read the order values (rules first).
   3. **Vertex AI Gemini** only for values the rules could not find; code checks the result again.
   4. Look up the order in **ServiceNow** and the tracker row in **SharePoint**.
   5. Act per template: send the Brightspeed email when everything matches, hold it for review when something is
      unclear, send the fallout alert when the order is not in ServiceNow. **Customer Delay (delay notice) only adds a
      work note in ServiceNow.**
   6. Store everything in **Cloud SQL (PostgreSQL)**: the Lumen email, its history, the Brightspeed email, the
      ServiceNow notes and fields, and the SharePoint update (table `email_audit`).
3. **Dashboard**: reviewers approve, fix, retry or close the emails that need a person.
4. **Cloud Logging / Monitoring** keep the logs (counts and statuses, no order data) and the metrics.

## Values to fill in (placeholders)

| Placeholder | What it is |
|---|---|
| `<GCP_PROJECT_ID>` | DIA's own Google Cloud project |
| `<REGION>` | Region of the cluster, Cloud SQL and Vertex AI (e.g. `us-east4`) |
| `<NAMESPACE>` | Kubernetes namespace for DIA |
| `<ARTIFACT_REGISTRY>` | Image repository, e.g. `<REGION>-docker.pkg.dev/<GCP_PROJECT_ID>/dia` |
| `<TAG>` | Image version |
| `<CLOUD_SQL_INSTANCE>` | Cloud SQL for PostgreSQL instance name |
| `<DB_PASSWORD>`, `<SERVICENOW_USER>`, `<SERVICENOW_PASSWORD>`, `<SHAREPOINT_TOKEN>` | Secret values (Secret Manager, never in git) |
| `<GATEWAY_NAME>`, `<GATEWAY_NAMESPACE>`, `<DASHBOARD_DOMAIN>` | The team's Gateway and the dashboard's address (frontend `k8s/httproute.yaml`) |

## One-time Google Cloud set-up

Run once with `gcloud` (DevOps may already have most of it). `PROJECT`, `REGION`, `NAMESPACE` are the values above.

```bash
gcloud services enable container.googleapis.com sqladmin.googleapis.com aiplatform.googleapis.com \
  secretmanager.googleapis.com artifactregistry.googleapis.com --project "$PROJECT"

# Google service account for the backend pod, with only the roles it needs
gcloud iam service-accounts create dia-backend --project "$PROJECT"
for role in roles/aiplatform.user roles/cloudsql.client roles/logging.logWriter roles/monitoring.metricWriter; do
  gcloud projects add-iam-policy-binding "$PROJECT" --role "$role" \
    --member "serviceAccount:dia-backend@$PROJECT.iam.gserviceaccount.com"
done
# Workload Identity: the Kubernetes service account dia-backend may act as it
gcloud iam service-accounts add-iam-policy-binding "dia-backend@$PROJECT.iam.gserviceaccount.com" \
  --role roles/iam.workloadIdentityUser \
  --member "serviceAccount:$PROJECT.svc.id.goog[$NAMESPACE/dia-backend]" --project "$PROJECT"

# Cloud SQL for PostgreSQL (private IP), database and user
gcloud sql instances create dia-pg --database-version=POSTGRES_16 --region "$REGION" \
  --tier=db-custom-1-3840 --network=default --no-assign-ip --project "$PROJECT"
gcloud sql databases create dia --instance dia-pg --project "$PROJECT"
gcloud sql users create dia --instance dia-pg --password "<DB_PASSWORD>" --project "$PROJECT"
```

DIA creates its tables itself on start (`storage.py`), so the database only needs to exist.

## Secrets

Keep the values in Secret Manager and give them to the pod as the Kubernetes Secret `dia-backend-secrets` with
the keys in `secret.example.yaml`. Two common ways:

- the GKE Secret Manager add-on or External Secrets (DevOps' choice), or
- by hand, without writing the values to a file:
  `kubectl create secret generic dia-backend-secrets -n "$NAMESPACE" --from-literal=DIA_DATABASE_URL=... ...`

Never commit a filled-in Secret.

## Deploy

1. Build and push the images from each repository's `Dockerfile` to Artifact Registry (DevOps pipeline).
2. Fill in the placeholders, create the Secret, then from the backend repository: `kubectl apply -k k8s/`.
3. From the frontend repository: `kubectl apply -k k8s/`, and add the route to the team's Gateway
   (`k8s/httproute.yaml` is an example).
4. Check: `kubectl get pods -n "$NAMESPACE"`, then `kubectl logs job/<latest dia-run job>` shows each run's counts.
   Pause the runs with `kubectl patch cronjob dia-run -n "$NAMESPACE" -p '{"spec":{"suspend":true}}'`.

## Vertex AI on a laptop

`pip install -e ".[gcp]"`, `gcloud auth application-default login`, then set `GOOGLE_CLOUD_PROJECT` and run with
`DIA_AI_PROVIDER=vertex` and `DIA_AI_MODEL=gemini-2.5-flash`. Check it with `python -m dia ai-check`.

## Limits of this step

- **Mailbox.** DIA reads Lumen emails from MailDev. On GKE the mailbox has to be Outlook through Microsoft Graph
  (a new source next to `src\dia\sources\maildev.py`); until then the CronJob's runs fail and say so in their logs.
- **One backend replica.** The mock ServiceNow/SharePoint store and outbox copies are on the pod's disk, and two
  runs must not overlap. With live ServiceNow and SharePoint this can grow later.
- **Sending.** Customer emails go out through the existing delivery classes; the SFMC connector is a later step.
- **Not yet deployed.** These files have not been applied to a cluster yet. Try them in a test namespace first.
