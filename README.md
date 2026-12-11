# DIA: Lumen to Brightspeed customer emails

DIA reads Lumen order emails, checks them against ServiceNow and SharePoint, and sends the Brightspeed customer
emails, with a dashboard for the emails that need a person. The code is in two parts, each ready to be its own
repository:

| Folder | What it is | On Google Cloud |
|---|---|---|
| [`backend/`](backend/README.md) | Python API and email workflow (package `dia`), its config, tests, `Dockerfile` and `k8s/` | GKE `dia-backend` + every-minute CronJob, Cloud SQL for PostgreSQL, Vertex AI Gemini, Secret Manager, Cloud Logging |
| [`frontend/`](frontend/README.md) | React dashboard for reviewers, `Dockerfile` with nginx, `k8s/` | GKE `dia-frontend` (human review UI) |
| `docs/` | Design documents, Power Automate export, SFMC templates | Not deployed; stays in this repository only |

## Run locally

1. Backend: PostgreSQL and MailDev, then `python -m dia serve` in `backend` (see [backend/README.md](backend/README.md)).
2. Frontend: `npm install` and `npm run dev` in `frontend` (see [frontend/README.md](frontend/README.md)).

The backend keeps its settings in `backend\config\dia_config.yaml`, its secrets in `backend\.env` (from
`backend\.env.example`, never committed), its records in PostgreSQL and its working files in `backend\data`.

## Google Cloud

The services from the design document (`docs\DIA_RebrandingEmail_AI_Vertex.docx`) and how to deploy them:
[backend/k8s/README.md](backend/k8s/README.md).

## One repository per part

Each folder has its own README, `.gitignore`, `Dockerfile` and Kubernetes files (`k8s/`), so it works as a repository root.
To copy a folder, with its git history, into a new empty repository:

```powershell
git subtree split --prefix=backend -b backend-only
git push <backend repository URL> backend-only:main
git subtree split --prefix=frontend -b frontend-only
git push <frontend repository URL> frontend-only:main
```
