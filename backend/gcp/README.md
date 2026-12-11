# DIA on Google Cloud

This folder adds the Google Cloud services from the design document (`docs\DIA_RebrandingEmail_AI_Vertex.docx`
and its zone diagram, in the main DIA repository) around the existing DIA backend. The email workflow itself
is unchanged.

| Zone in the diagram | Google Cloud service | In DIA |
|---|---|---|
| Ingestion | Cloud Scheduler, every minute | Job `dia-every-minute` starts the workflow (`setup.sh trigger`) |
| Orchestration | Google Workflows (durable steps, retries) | `workflow.yaml`: calls `POST /api/pipeline/run` (the dashboard's Run now) with retry and backoff |
| Processing | Cloud Run | Service `dia-backend` (this folder's `Dockerfile`), service `dia-frontend` (the frontend repository) |
| AI / GenAI | Vertex AI Gemini (Flash-class) | `ai.provider: vertex`: the AI scan signs in as the service account, no API key |
| Shared services | Secret Manager | ServiceNow user and password, SharePoint token, given to the backend as environment variables |
| Shared services | Cloud Logging | On Cloud Run every log line is JSON with a severity (`src\dia\cloud_logging.py`) |
| Shared services | Cloud Monitoring | Cloud Run, Workflows and Cloud Scheduler send their metrics automatically |
| Human review | Cloud Run UI | The dashboard (`dia-frontend`); only people you allow can open it |
| Build | Cloud Build, Artifact Registry | `cloudbuild.yaml` runs the tests, builds the image and deploys it |

## How one run works (the workflow)

1. **Cloud Scheduler** starts the workflow `dia-run` every minute.
2. **Google Workflows** calls the backend: `POST /api/pipeline/run`. If the backend is busy or down it retries
   (up to 3 times, waiting 10 s, 20 s, 40 s). Running twice is safe: DIA skips mails it already stored.
3. **Backend (Cloud Run)** runs the same DIA steps as the dashboard's Run now:
   1. Fetch the new Lumen emails and skip duplicates.
   2. Find the template (category) and read the order values (rules first).
   3. **Vertex AI Gemini** only for values the rules could not find; the result is checked again by code.
   4. Check the order in **ServiceNow** and the tracker in **SharePoint** (credentials from **Secret Manager**).
   5. Build the Brightspeed email. Clean matches are sent; anything unclear goes to **Pending review**, and
      orders not found go to **Fallouts**.
4. **Dashboard (Cloud Run UI)**: reviewers approve, fix, retry or close the emails that need a person.
5. **Cloud Logging / Monitoring** keep the logs (counts and statuses, no order data) and the metrics.

## Values to fill in (placeholders)

Nothing in these files is tied to a real project. Replace the placeholders when the DIA project exists:

| Placeholder | What it is | Where it is used |
|---|---|---|
| `<GCP_PROJECT_ID>` / `PROJECT_ID` | DIA's own Google Cloud project | `setup.sh`, `gcloud builds submit`, `GOOGLE_CLOUD_PROJECT` |
| `<REGION>` | Region for Cloud Run, Workflows, Scheduler, Artifact Registry and Vertex AI (default `us-central1`) | `REGION` in `setup.sh`, `_REGION` in `cloudbuild.yaml` |
| `<BACKEND_URL>` | The backend's address after deploy | Frontend `_BACKEND_URL`, Workflows `DIA_BACKEND_URL` (set by `setup.sh trigger`) |
| `<https://DASHBOARD_DOMAIN>` | The dashboard's address, if it calls the backend directly | Backend `DIA_FRONTEND_ORIGIN`, frontend `VITE_API_BASE_URL` |
| `<NETWORK>` / `<SUBNET>` | VPC network the dashboard uses to reach the internal backend (default `default`) | Frontend `_NETWORK`, `_SUBNET`; `SUBNET` in `setup.sh` |
| Secret values | ServiceNow user and password, SharePoint token | Secrets `dia-snow-user`, `dia-snow-password`, `dia-sp-access-token` |
| Reviewers' group | Who may open the dashboard | IAP on `dia-frontend` |

## Settings the backend reads (any platform)

The DevOps team may deploy DIA differently (for example GKE instead of Cloud Run). The backend only needs:

| Setting | Value |
|---|---|
| Port | `PORT` (default 8080); the start command is `python -m dia serve --host 0.0.0.0 --port $PORT` |
| Health check | `GET /api/health` returns `{"status": "ok"}` |
| Run endpoint | `POST /api/pipeline/run` (called every minute by the scheduler) |
| Vertex AI | `DIA_AI_PROVIDER=vertex`, `DIA_AI_MODEL`, `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION`; the service account needs the Vertex AI User role |
| Secrets | `DIA_SNOW_USER`, `DIA_SNOW_PASSWORD`, `SP_ACCESS_TOKEN` as environment variables |
| Dashboard address | `DIA_FRONTEND_ORIGIN` when the dashboard is on another address |
| Logs | `DIA_LOG_FORMAT=json` (automatic on Cloud Run) |
| Request timeout | At least 300 seconds for the run endpoint |

Who can reach what:

- `dia-backend` accepts only internal traffic (`--ingress=internal`): the frontend through the VPC network,
  plus Workflows and Cloud Scheduler in the same project. It is not reachable from the internet.
- `dia-frontend` is deployed with `--no-allow-unauthenticated`. Turn on Identity-Aware Proxy (IAP) for it and
  allow the reviewers' group, so people sign in with their company account.
- Each part has its own service account with only the roles it needs (see `setup.sh`). Only `dia-backend`
  can read the secrets, and only it can call Vertex AI.

## Deploy

Run these in Cloud Shell from the `backend` folder. You need Owner (or equivalent) on the project once.

1. Project set-up: `bash gcp/setup.sh`. It enables the APIs and creates the Artifact Registry repository, the
   service accounts and roles, and the three secrets. It also turns on Private Google Access for the subnet.
2. Add the secret values, one at a time (the value is not echoed and not stored in shell history):

   ```bash
   read -rs VALUE && printf '%s' "$VALUE" | gcloud secrets versions add dia-snow-user --data-file=-
   ```

   Repeat for `dia-snow-password` and `dia-sp-access-token`.
3. Deploy the backend:

   ```bash
   gcloud builds submit --config gcp/cloudbuild.yaml \
     --service-account=projects/PROJECT_ID/serviceAccounts/dia-build@PROJECT_ID.iam.gserviceaccount.com
   ```

4. Start the every-minute run: `bash gcp/setup.sh trigger`. Pause it with
   `gcloud scheduler jobs pause dia-every-minute --location REGION`.
5. Deploy the frontend from the frontend repository (its README), with the backend URL from
   `gcloud run services describe dia-backend --region REGION --format 'value(status.url)'`.

Settings: `REGION` (default `us-central1`) and `SUBNET` (default `default`) for `setup.sh`. In
`cloudbuild.yaml` the substitutions are `_REGION`, `_AI_MODEL` (check the current Gemini Flash model name in
Vertex AI Model Garden) and `_SECRETS`.

## Vertex AI on a laptop

To try the Vertex AI provider locally: `pip install -e ".[gcp]"`, `gcloud auth application-default login`,
then set `GOOGLE_CLOUD_PROJECT` and run with `DIA_AI_PROVIDER=vertex` and `DIA_AI_MODEL=gemini-2.5-flash`
(or set `provider` and `model` under `ai:` in `config\dia_config.yaml`). Check it with `python -m dia ai-check`.

## Limits of this first step

- **Mailbox.** DIA still reads Lumen emails from MailDev. MailDev uses SMTP, which Cloud Run cannot serve, so
  on Google Cloud the run endpoint answers 503 until a cloud mail source is added. The design's next step is
  Outlook through Microsoft Graph (delta query every minute), as a new source next to `src\dia\sources\maildev.py`.
- **Database.** The SQLite database is inside the container, so it is lost when the instance restarts, and
  only one instance may run (`--max-instances=1`). Move it to Cloud SQL or Firestore before real use.
- **Sending.** Customer emails still go out through the existing delivery classes. The design's Salesforce
  Marketing Cloud connector is a later step.
- **ADK agents.** The design's Google ADK agents are not added yet. The AI scan already uses Vertex AI Gemini
  for the one narrow task it has (reading values from the Lumen email); everything else stays deterministic
  code, as the design asks.
- **Not yet run on a project.** These files have not been deployed to a Google Cloud project yet. Run
  `setup.sh` and the builds on a test project first.
