# DIA dashboard (frontend)

The **DIA Customer Emails** dashboard: a React + Vite app where reviewers see every Lumen email DIA handled and
approve, fix, retry or close the ones that need a person. It reads everything from the DIA backend
(the `backend` folder, its own repository) under `/api`.

## Run locally

Start the backend first (`python -m dia serve` in the backend, port 8000), then:

```powershell
npm install
npm run dev
```

The dashboard runs on http://localhost:5173. Vite forwards `/api` to `http://127.0.0.1:8000`; set
`DIA_API_URL` to use another backend address. It opens on the **last 30 days**; the date range (Today, Last 7 days,
Last 30 days, Custom) drives the totals, panels and email table.

`npm run build` writes the production files to `dist\`.

Code layout (`src\`): `pages\` holds the screens, `components\` the shared pieces ported from the AegisQA frontend (Sidebar, StatusBadge, ConfirmModal, ToastProvider, Skeleton, EmptyState, Stepper), `lib\format.js` all labels and status wording, `api.js` the backend calls. Colours are CSS variables at the top of `index.css` (Brightspeed yellow sidebar, yellow buttons, orange accents; set `--sidebar-bg` to switch the sidebar to orange). The sidebar shows the Brightspeed logo (`public\brightspeed-logo.png`) on a white panel, and the browser tab uses its mark (`public\brightspeed-mark.png`).

| Page | What it shows |
|---|---|
| **Dashboard** | System status, 6 totals (Received, Sent to customer, **Not sent** split into pending review and fallout, Pending review, Fallouts, Skipped), why emails needed attention, counts by template (click a number: one email opens directly, several filter the email table to exactly those emails), and the email table (search, status, template filters, 25 rows per page, CSV export). **Run now** delivers any new Lumen emails waiting in the backend's `data\mail_queue` to the inbox, then fetches and processes every new mail. |
| **Review queue** | Every open item whatever its date: emails ready to approve, emails waiting for a value to be fixed, mismatches and other failures. |
| **Fallouts** | Open "order not found in ServiceNow" emails. |
| **Sent emails** | Finished workflows in the date range. |
| **Email (Review / Inspect)** | Template data with the Lumen label each value came from, the Lumen email next to the Brightspeed email, the ServiceNow comparison, emails sent for the entry (Inspect shows the exact HTML), and the history. Actions depend on the status: Approve & send, Reject, Save and rebuild email, Retry, Close as handled manually. |
| **Fallout view** | What happened, how to resolve, a resolution note, and Retry. |
| **ServiceNow checks / SharePoint tracker / Email templates / Audit log** | Comparisons, the tracking list, the outbound templates as stored, and every event. |

## Run on Google Cloud (Cloud Run)

This is the "Human Review Zone (Cloud Run UI)" of the design. The `Dockerfile` builds the app and serves it with
nginx. nginx also forwards `/api` to the backend given in `BACKEND_URL`, so the browser only talks to the dashboard's
own address.

1. Do the project set-up and deploy the backend first (the backend's `gcp/README.md`).
2. Deploy from this folder, with the backend URL (no trailing slash):

   ```bash
   gcloud builds submit --config gcp/cloudbuild.yaml \
     --substitutions=_BACKEND_URL=https://dia-backend-....run.app \
     --service-account=projects/PROJECT_ID/serviceAccounts/dia-build@PROJECT_ID.iam.gserviceaccount.com
   ```

3. Let reviewers in: in the Cloud Console open Cloud Run → `dia-frontend` → Security, turn on Identity-Aware Proxy,
   and give the reviewers' group the "IAP-secured Web App User" role. Nobody else can open the dashboard.

If the backend is not behind this nginx (for example DevOps puts it on `https://<domain>/be`), build with
`--build-arg VITE_API_BASE_URL=https://<domain>/be` (or set `VITE_API_BASE_URL` for `npm run build`), and set
`DIA_FRONTEND_ORIGIN` on the backend to the dashboard's address.

The service sends all its outgoing traffic through the VPC network (`--vpc-egress=all-traffic`), because the backend
only accepts internal traffic. Settings in `gcp/cloudbuild.yaml`: `_REGION`, `_BACKEND_URL`, `_NETWORK`, `_SUBNET`.
These files have not been deployed to a Google Cloud project yet; try them on a test project first.
