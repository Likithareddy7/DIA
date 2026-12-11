# DIA POC: Intake Automation

Proof of concept for the first step of the DIA action plan. DIA reads Lumen order and case mails from a mailbox, applies the Power Automate routing rules exported in `docs\DIA_20261123070625`, extracts fields from the HTML tables, renders and sends the outbound mails, updates the configured ServiceNow and SharePoint integrations (mock or live adapters), and shows the results on the React dashboard.

Filtering and routing (which template a mail belongs to) are rule-based and follow the Power Automate flow. Reading the fields uses label rules plus an AI scan. Emails are sent automatically after all required values are validated, the ServiceNow record matches, and the SharePoint duplicate check passes; incomplete or ambiguous emails go to review (see "AI scan and column checks").

## Architecture

```
MailDev (open-source SMTP + REST mailbox)
        |  SMTP send (samples, outbound replies)        REST read  /api/email
        v                                                       |
  +-------------------------------------------------------------v-----------+
  |  backend  (Python package `dia`)                                        |
  |  sources/maildev.py  ->  processing/routing.py (Power Automate gate)    |
  |        -> processing/parse.py + html_extract.py (fields from tables)   |
  |        -> workflow.py (branch per sender / subject, like the flow)     |
  |        -> integrations (ServiceNow, SharePoint: mock JSON store)       |
  |        -> delivery.py (Outbox JSON / SMTP; same interface)             |
  |        -> storage.py (PostgreSQL) ->  api.py (FastAPI)                  |
  +---------------------------------------------------------------------+---+
                                                                        |  /api  (Vite proxy)
                                                                        v
                                                  dia-dashboard (React + Vite)
```

### Delivery layer

`delivery.py` defines one small interface: `send(mail) -> result`. The workflow calls only that interface and never knows where the mail goes.

| Implementation | What it does | Used by |
|---|---|---|
| `OutboxDelivery` | Writes a formatted JSON file to `data\outbox` | default, offline POC |
| `SmtpDelivery` | Sends through an SMTP server (MailDev locally) | `run --smtp`, and the sample sender |
| `CompositeDelivery` | Runs several deliveries | combines the above |

When SFMC or a real Outlook/Graph sender is ready, add a class with the same `send` method and register it in `service.py`. The workflow code does not change.

## Prerequisites

### 1. Python and Node

- Python 3.12 (3.11+ is fine)
- Node.js 18+ (this machine has v24)

### 2. MailDev (the mailbox)

MailDev is an open-source fake mail server with a web UI and a REST API. It replaces classic Outlook, which cannot be installed on the company laptop.

Start it once in its own terminal, and keep it running:

```powershell
npx maildev@3.0.0 --smtp 1025 --web 1080 --mail-directory C:\Users\nandhagopalr\Desktop\DIA\data\maildev
```

- Web UI: http://localhost:1080/ (open the root URL). Do not add `index.html`: the UI builds its API path from the URL, so `/index.html/api/...` returns 404 and the mail list shows "Failed to load emails".
- SMTP: `127.0.0.1:1025` (used to send)
- REST: `http://127.0.0.1:1080/api/email` (list) and `/api/email/{id}` (one mail).

The `dia-inbox@dia.local` address in `config\dia_config.yaml` is the "DIA folder". MailDev has no folders, so DIA uses a dedicated mailbox address.

**How Python marks a mail as read:** MailDev sets `read: true` when a mail is opened through `GET /api/email/{id}`. The reader lists the mailbox, keeps only mails addressed to the DIA folder, then opens each one by id. That open is the read action, so it also gives the full mail. New mail arrives with `read: false` (checked with an SMTP probe), and after `python -m dia run` every processed mail shows `read: true`.

### 3. ServiceNow (live mode)

- Your ServiceNow PDI instance. Set its Table API URL as `servicenow_table_url` in `config\dia_config.yaml`, in the form `https://<instance>.service-now.com/api/now/table/<table>`.
- A technical user with read and write access to table `u_sn_ind_tmt_orm_ew_dia_order_form_details`.
- Put the credentials in the `.env` file at the DIA root (created from `.env.example`, git-ignored):

```
DIA_SNOW_USER=<your PDI user>
DIA_SNOW_PASSWORD=<your PDI password>
```

- In `config\dia_config.yaml`, change `servicenow_mode: mock` to `servicenow_mode: live`.
- Network access from the laptop, usually through a VPN or IT approval.

### 4. SharePoint (live mode)

- The site URL and list display name, for example `https://<tenant>.sharepoint.com/sites/<site>` and `DIA Orders AI Testing` (the list the CSV in `docs\SharePointList_UAT` came from).
- Put the token in `.env` as `SP_ACCESS_TOKEN=<token>`. Tokens expire after about an hour, so replace it when a run fails with 401.
- In `config\dia_config.yaml`, set `sharepoint_mode: live`, `sharepoint_site_url` (`https://infics-my.sharepoint.com/personal/nandhagopalr_infinite_com`), and `sharepoint_list_title: DIA_emails`.
- The list needs the columns used by DIA (`Title`, `IPConfigEmailSentOn`, `DemarcInfo`, and the other `*SentOn` flags).

**How to get the token (personal SharePoint):**

1. Open the site in Edge or Chrome and sign in: `https://infics-my.sharepoint.com/personal/nandhagopalr_infinite_com` (any page on the site works).
2. Press F12, open the **Network** tab, reload the page, and click any request to `infics-my.sharepoint.com/_api/...`.
3. In **Headers**, copy the value after `Authorization: Bearer ` (the long string, without the word `Bearer`).
4. Paste it into `.env` as `SP_ACCESS_TOKEN=...`, save, and restart the backend.

This is a quick path for a demo, not a permanent one. A cleaner option is an Azure AD app registration with delegated `Sites.ReadWrite.All` permission, which needs IT approval on the company tenant. Ask IT before relying on it.

**Restart rule:** `.env` is read once, when the backend process starts. After editing it, stop `python -m dia serve` (Ctrl+C) and start it again. The dashboard (`npm run dev` in `dia-dashboard`) does not read these values, so it does not need a restart.

Live mode is tested with a fake local REST server (`tests\test_live_sharepoint.py`), so the first real run against the tenant is the first time the live calls meet the real service. The lookup is `Title eq '<OrderNumber>'` on the list named in `sharepoint_list_title`.

Until these values are set, both integrations keep running on the mock JSON store in `data\`.

### 5. PostgreSQL (the database)

DIA stores everything in PostgreSQL: the Lumen emails, their history (the Audit Log), the Brightspeed emails sent, and the email audit trail. Install PostgreSQL 15 or newer and create DIA's login and two databases once (`dia` for the app, `dia_test` for the tests):

```sql
-- run as a Postgres superuser, e.g.  psql -d postgres
CREATE ROLE dia LOGIN PASSWORD 'dia';
CREATE DATABASE dia OWNER dia;
CREATE DATABASE dia_test OWNER dia;
```

- The connection is `app.database_url` in `config\dia_config.yaml` (`postgresql://dia:dia@localhost:5432/dia`). For another server or password, set `DIA_DATABASE_URL` in `.env` instead of editing the file.
- DIA creates its tables on start. Tests use `dia_test` (`DIA_TEST_DATABASE_URL` overrides it), each test in its own throwaway schema.
- `python -m dia reset-demo` saves every table to `data\backups\before-reset-<time>\database.json` before clearing them.

Tables:

| Table | Holds |
|---|---|
| `mails` | Each Lumen email received (sender, subject, time, full text and HTML), its template and status |
| `events` | The history of each email: received, AI scan, held, approved, email sent, ServiceNow updated, SharePoint tracker updated, notes |
| `sent_emails` | Every Brightspeed email and fallout alert sent (recipients, subject, HTML) |
| `email_audit` | One row each time DIA acted on a Lumen email: the Lumen email, the Brightspeed email, the ServiceNow order notes, work notes and every field changed, and the SharePoint tracker flag and sent-on value. Rows are never changed. Read it with `GET /api/email-audit?order_number=...` |
| `comparisons` | Lumen email value vs ServiceNow value, per field |
| `mail_reviews` | Values read from the Lumen email and the prepared Brightspeed email (JSON), for review and retry |
| `runs` | Each fetch from the mailbox |

## Backend: step by step

Run these from the `backend` folder.

```powershell
cd backend
python -m pip install -e ".[dev]"
python -m pytest
python -m dia send-samples
python -m dia send-html
python -m dia run --reset
python -m dia serve
```

| Command | What it does |
|---|---|
| `python -m pip install -e ".[dev]"` | Installs the `dia` package in editable mode (changes to `src\` take effect at once) plus the test tools (`pytest`, `httpx`). It reads `pyproject.toml`, which lists the runtime dependencies (FastAPI, uvicorn, PyYAML). |
| `python -m pytest` | Runs `tests\test_pipeline.py`. It runs all 28 samples through the real pipeline and checks each outcome, the rerun skip, and the routing cases. |
| `python -m dia send-samples` | Sends sample mails for enabled templates through MailDev SMTP to `dia-inbox@dia.local`; includes the attached-style Lumen Order Confirmation sample when that route is enabled. Needs MailDev running. |
| `python -m dia send-html` | Sends each top-level `.html` file in `data\mail_queue` to the MailDev DIA inbox. The filename (without `.html`) is the subject; successfully sent files move to `data\mail_queue\sent` to prevent sending them again. |
| `python -m dia run --reset` | Clears DIA's PostgreSQL tables and the mock ServiceNow/SharePoint store, reads the mailbox through MailDev REST, and automatically sends eligible outbound mail. |
| `python -m dia run --reset --auto-send` | Legacy alias; eligible mail is already sent automatically by default. The sample result is `SENT 21, FAILED 7`. |
| `python -m dia serve` | Starts the REST API on `http://127.0.0.1:8000` (docs at `/docs`). The dashboard reads from it. |

Other commands:

- `python -m dia run` runs without `--reset`. Mails already stored are skipped, so the summary shows duplicates.
- Add HTML files to `data\mail_queue` and run `python -m dia send-html` to deliver them to MailDev; use `python -m dia send-html --folder path\to\folder` to select another folder. Each file is sent as HTML, with its filename as the default subject and the configured sender as the default From address. Optional `<meta name="dia-subject" content="...">` and `<meta name="dia-sender" content="...">` tags in the HTML `<head>` set those email headers for routing tests. Only successful sends are archived under a `sent` subfolder; a failed send leaves that file queued.
- `python -m dia run --smtp` also sends outbound mails through SMTP (MailDev), not only to the outbox.
- `python -m dia write-samples --out data\samples` writes the 28 samples as `.eml` files, to upload or inspect by hand.

### Why there is no venv step or `requirements.txt` in the main flow

`pip install -e ".[dev]"` reads the dependency list from `pyproject.toml` and installs everything into the active Python. For a POC this is enough. A virtual environment is still recommended for isolation, but it is optional. `backend\requirements.txt` only contains `-e .[dev]`, so `pip install -r requirements.txt` gives the same result. Do not add a `python -m pip` line inside that file, because pip cannot parse it.

## Dashboard

```powershell
cd dia-dashboard
npm install
npm run dev
```

The dashboard (**DIA Customer Emails**) runs on http://localhost:5173. Vite proxies `/api` to the backend on port 8000, so start `python -m dia serve` first. It opens on the **last 30 days**; the date range (Today, Last 7 days, Last 30 days, Custom) drives the totals, panels and email table.

Code layout (`dia-dashboard\src`): `pages\` holds the screens, `components\` the shared pieces ported from the AegisQA frontend (Sidebar, StatusBadge, ConfirmModal, ToastProvider, Skeleton, EmptyState, Stepper), `lib\format.js` all labels and status wording, `api.js` the backend calls. Colours are CSS variables at the top of `index.css` (Brightspeed yellow sidebar, yellow buttons, orange accents; set `--sidebar-bg` to switch the sidebar to orange). The sidebar shows the Brightspeed logo (`public\brightspeed-logo.png`) on a white panel, and the browser tab uses its mark (`public\brightspeed-mark.png`).

| Page | What it shows |
|---|---|
| **Dashboard** | System status, 6 totals (Received, Sent to customer, **Not sent** split into pending review and fallout, Pending review, Fallouts, Skipped), why emails needed attention, counts by template (click a number: one email opens directly, several filter the email table to exactly those emails), and the email table (search, status, template filters, 25 rows per page, CSV export). **Run now** delivers any new Lumen emails waiting in `data\mail_queue` to the inbox, then fetches and processes every new mail (see below). |
| **Review queue** | Every open item whatever its date: emails ready to approve, emails waiting for a value to be fixed, mismatches and other failures. |
| **Fallouts** | Open "order not found in ServiceNow" emails. |
| **Sent emails** | Finished workflows in the date range. |
| **Email (Review / Inspect)** | Template data with the Lumen label each value came from, the Lumen email next to the Brightspeed email, the ServiceNow comparison, emails sent for the entry (Inspect shows the exact HTML), and the history. Actions depend on the status: Approve & send, Reject, Save and rebuild email, Retry, Close as handled manually. |
| **Fallout view** | What happened, how to resolve, a resolution note, and Retry. |
| **ServiceNow checks / SharePoint tracker / Email templates / Audit log** | Comparisons, the tracking list, the outbound templates as stored, and every event. |

### Demo: Enabled customer updates

`enabled_templates` at the end of `config\dia_config.yaml` lists the templates DIA processes; the demo enables Order Confirmation, Customer Commit Date, IP Config, and Connection Notice. Lumen emails for other templates are ignored (not stored, not answered; Run now reports how many), and the dashboard's template filters, counts, and Templates page show only the enabled templates (plus the fallout alert for an order that is not in ServiceNow). Remove the list to process every template again.

### Run now (demo flow)

1. Put Lumen emails as `.html` files in `data\mail_queue` (same format as `python -m dia send-html`; `<meta name="dia-sender">` and `<meta name="dia-subject">` set the headers).
2. Click **Run now**. DIA sends those files to the MailDev inbox (as if Lumen sent them; each file moves to `data\mail_queue\sent`), then reads every new mail and runs the workflow.
3. Fallout alerts go out at once, and so do clean customer emails; the customer emails that need a person wait in the Review queue (see "Review gate and fixes"). With `maildev.send_outbound: true` (the default in `config\dia_config.yaml`), every email DIA sends also shows in MailDev at http://localhost:1080. MailDev keeps them locally; nothing reaches a real mailbox, and all configured recipients are dummy `@example.com` addresses.

### Checking the ServiceNow update

When a customer email is sent, DIA writes the order notes (`u_m_order_notes`, copied to `u_work_notes`) and the template's date field to the order in ServiceNow. To see that it happened:

- **Email page → ServiceNow order panel:** reads the order live from ServiceNow (order notes, work notes, the date field, last updated time and user), says whether it still holds the note DIA wrote, and has **Open in ServiceNow** to jump to the record in the portal. **Refresh** reads it again.
- **History and Audit log:** a "ServiceNow order updated" entry with the exact note DIA wrote and the time.
- **Sent emails page:** a ServiceNow column, "✓ Updated <time>" or "✗ Not updated", for every sent email.

### Review gate and fixes

Settings: the `review` section of `config\dia_config.yaml` (email levels).

- **Successful customer emails send automatically.** `python -m dia run` and **Run now** send when all needed values are present, match ServiceNow, and the SharePoint duplicate flag is clear. ServiceNow and SharePoint are updated after delivery. **Approve & send** remains available for items intentionally held in review.
- **Blank values are filled by the system from ServiceNow.** When a value is blank or missing in the Lumen email and the ServiceNow order form has it, DIA fills it (not the AI, not the reviewer) and the email waits only for approval (`SYSTEM_FILLED`, "Filled from ServiceNow · approve only"; the field is marked "Filled by system" and cannot be edited). Sources: Service location = `u_frm_l_street_address`, `u_frm_l_city`, `u_frm_l_state_or_province` `u_frm_l_zip_or_postal_code` (as the flow builds `GET_SITE_ADDRESS`); Service ID = `u_ln_serviceid`; Customer name = `u_frm_o_customer_name` (else `u_m_customer_name`); Product, IP version and the IP values = the columns DIA compares (`u_m_product_id`, `u_m_ip_version`, `u_m_wan_ipv4`, `u_m_cust_peer_ipv4`, `u_lumen_peer_ipv4`, `u_m_lan_ipv4`). Code: `backend\src\dia\processing\system_fill.py`.
- **Blank in ServiceNow, present in the Lumen email: the Lumen value is used.** A compared value that is blank in ServiceNow does not stop the email (the ServiceNow comparison shows "Blank in ServiceNow · Lumen value used"); after sending, DIA writes the IP values to ServiceNow as usual. Only a value that differs from ServiceNow stops it. Code: `backend\src\dia\processing\compare.py`.
- **Missing or malformed values go to review, not to FAILED.** A missing required column, an IP value that is not an address or network, or a date that cannot be read leaves the email `PENDING` with the reason (a blank value the ServiceNow order form has is filled by the system instead, see above). The reviewer enters the value (from the order form or Lumen) and saves; after validation and successful ServiceNow/duplicate checks, DIA sends it automatically. Nothing is guessed.
- **Higher-level emails make lower-level ones unnecessary.** Levels per order (`review.email_levels`): 1 Order Confirmation; 2 Customer Commit Date, IP Config, FOC, Technician Dispatch; 3 Connection Notice. If a higher-level email was already sent for the order (its SharePoint flag is set), a lower-level email is not sent: status Skipped, reason `SUPERSEDED` ("Connection Notice already sent for this order, so the IP Config email is not needed"). Emails of the same level are all sent. The check runs again at Approve & send, so an email waiting in the queue is not sent once a higher-level one went out.
- **Fallout alerts go out at once.** When the order is not in ServiceNow, the internal fallout alert is sent immediately (it does not wait for approval) and the email is `FAILED` / `ORDER_NOT_FOUND`. After the order form is fixed, **Retry** runs the workflow again; if all checks pass, the customer email sends automatically. A retry never sends the alert a second time.
- **Order Confirmation validates the customer name and service location against ServiceNow.** The Lumen order number is the lookup key; a customer name or normalized location mismatch (or a missing ServiceNow value) blocks the customer email. The outgoing confirmation uses the customer name and address from the ServiceNow order, BCCs `notifications.order_confirmation_bcc` plus the ServiceNow sales contact, then records the confirmation date, processing status, notes, and SharePoint sent flag.
- **Retry** is also allowed for mismatches. It stays blocked for `STORE_ERROR` and `SEND_ERROR`, which may have partly completed; close those with a note instead.
- **SharePoint row:** every customer template now finds or creates the order's tracking row (before, only IP Config created it, so other templates failed on a new order).
- **History:** every processing result and reviewer action is written to the `events` table, and every sent email (with its HTML) to `sent_emails`. Monthly counts use these, so a fallout that was later fixed still counts as a fallout.

**MailDev:** MailDev only shows mails that are in its mail directory. Start it with `--mail-directory` (see section 2), then run `python -m dia send-samples` once after each MailDev restart.

## AI scan and column checks

The template is chosen by the Power Automate rules (sender and subject). For the five customer-email
templates, DIA then fills the template from the Lumen email in two ways at once:

- **Label rules** read every column they know (case and row order do not matter).
- **The AI scan** reads the email and looks for every column that template needs, whether or not the rules found it.
  A value only the AI found (for example because Lumen renamed "LAN IPv4" to "Customer LAN range") fills the template.
  A value where the AI and the rules disagree keeps the rules' value and is flagged.

Each email is then checked against the expected Lumen layout for its template
(`backend\src\dia\processing\layout.py`, edit it when Lumen's standard layout changes):

| Lumen email | Status |
|---|---|
| Every column, expected labels and order | Automatically sent after normal validation |
| A label in a different case (`Order Number` for `Order number`) or a known alternative (`Address ID`) | Automatically sent after normal validation |
| Columns in a different order | Automatically sent after normal validation |
| A column the template needs is blank or missing and the ServiceNow order has it (e.g. Service location) | Pending review · Filled from ServiceNow · approve only |
| A column the template needs is missing and ServiceNow does not have it either | Pending review · Missing column: … |
| A value is blank in ServiceNow but present in the Lumen email | Lumen value used; automatically sent after normal validation |
| Value found only by the AI | Automatically sent after format, ServiceNow, and duplicate checks pass |
| AI and rules read different values | Pending review · AI read a different value |

Values are read wherever they are. Case, label, and position variations do not block a validated send.
An unresolved disagreement, missing value, malformed value, ServiceNow mismatch, or duplicate still prevents sending.
Successful AI-assisted sends appear in the email history and audit log as **Automatically sent after AI validation**.
Code: `backend\src\dia\processing\ai_extract.py`, `layout.py`, `pipeline.py`.

**Set up (Claude, the default in `config\dia_config.yaml`):**

1. Put the key in the `.env` file in the project root: `ANTHROPIC_API_KEY=...` (see `.env.example`). Never put it in the config file or commit it; `.env` is ignored by git. The Anthropic account needs API credit.
2. Check it: `python -m dia ai-check` sends one small test email and prints what Claude found (expected: `198.51.100.0/29` under "Customer LAN range").
3. Start DIA as usual. The dashboard's status strip shows "AI scan: claude-opus-5-5 · key set".

DIA calls Claude (`claude-opus-5-5`, low effort) through the official `anthropic` SDK with structured outputs, so the answer is always JSON in the expected shape. A refused request is retried on a fallback model by the API (server-side fallbacks). With Claude, the email text is sent to Anthropic, so use test data or get approval before using real customer emails.

**Gemini** (`provider: gemini`, `model: gemini-2.5-flash`, key in `GEMINI_API_KEY`): both kinds of Google key work: Vertex AI express mode keys (start with `AQ.`) and Google AI Studio keys (start with `AIza`); DIA picks the endpoint from the key. With Gemini, the email text is sent to Google, so use test data or get approval before using real customer emails.

**Other models:** for a local model that keeps the email on your machine, install Ollama (https://ollama.com), run `ollama pull qwen2.5:3b`, and set `provider: ollama`, `model: qwen2.5:3b`, `base_url: http://127.0.0.1:11434`. For LM Studio, vLLM, Azure OpenAI or OpenAI set `provider: openai_compatible`, `base_url` to a URL ending in `/v1`, and the key (if any) in `DIA_AI_API_KEY`. To switch the AI off, set `enabled: false`; DIA then works exactly as without it.

**Safeguards:**

- The AI scans every customer-template email (Order Confirmation, IP Config, FOC, Technician Dispatch, Connection Notice), so every such email's text is sent to the model. Templates that update ServiceNow directly never use it.
- The model must say which label each value was under. A value is kept only if it appears in the email word for word and passes the same checks as the rules (for example a valid IP address or network); otherwise it is ignored and the field stays "Missing". A label the model invents is not shown.
- An AI-found value is accepted only if it appears in the email and passes the same format validation as rule-found values. It can be sent automatically when the ServiceNow and duplicate checks also pass. Successful AI-assisted sends are explicitly marked in the audit log; unresolved disagreements and invalid or missing values stay in review.
- If the model is not running or answers badly, nothing breaks: the label rules and column checks still run, a missing value waits for a reviewer, and the AI error is in the email's history.
- Each scan is in the email's history and the audit log (what was found, under which label, which model, how long it took).

The automated tests use a fake model and stand-in servers (no key or network needed). Run `python -m dia ai-check`, and try a few renamed-label emails, before a demo.

## Power Automate logic (what DIA mirrors)

Source: `docs\DIA_20261123070625\...\definition.json` and `docs\DIAEmail_Invoke&TriggerWF.docx`.

1. **Gate**: the mail is processed only if it matches one of the subject and sender rules (order specialist, CareResponseRouting, Lumen connection notice, demarcation info, Brightspeed no-reply, customer delay). Otherwise it is `NOT_MATCHED` and ignored.
2. **Branch on sender and subject**: each branch sets the ServiceNow fields to update. Salesforce fallouts from `no-reply@brightspeed.com` use lines 2, 4, and 6 of the body (Opportunity ID, BAN, product).
3. **Lookup**: the order is found in ServiceNow by `u_opportunityid` (the Lumen "Order number" value, e.g. `BRSPD13679`). The customer notification address is read from `u_contactemail` and the sales contact (BCC) from `u_brspsalescontactemail`. If it is found, the record is patched and no mail is sent. If not, a fallout mail goes to the Brightspeed recipients and the record is marked `FAILED` with `ORDER_NOT_FOUND`.

### Known difference from the flow

The flow appends a literal " PM" to every date. DIA stores the real date-time and does not append " PM", so morning times are not mislabelled.

## Sample mails

`data\samples` holds the samples as `.eml` files. The catalogue in `backend\src\dia\samples.py` contains 7 template families with 4 variants each (28 mails):

- Variants 1 to 3 are seeded in the mock ServiceNow store.
- Variant 4 is not seeded and follows the fallout path (`ORDER_NOT_FOUND`).

The expected result after `run --reset` is `SENT 21`, `FAILED 7`; successful customer-bound sends are automatic, while failed or incomplete items remain available in the dashboard for review.

## Disabled scripts

`scripts\send_samples_to_outlook.py` is kept for reference but every line is commented out. It used Outlook COM, which needs classic Outlook installed and signed in, so it is not used.

## Tests

```powershell
cd backend
python -m pytest
```

