// Labels and formatting shared by every page. Keep wording here so the screens stay consistent.

export const TEMPLATE_LABELS = {
  ORDER_CONFIRMATION: "Order Confirmation",
  CUSTOMER_COMMIT_DATE: "Customer Commit Date",
  IP_CONFIG: "IP Config",
  FOC: "FOC",
  TECHNICAL_DISPATCH: "Technician Dispatch",
  CONNECTION_NOTICE: "Connection Notice",
  CUSTOMER_DELAY: "Customer Delay",
  DEMARCATION_INFO: "Demarcation Info",
  SALESFORCE_FALLOUT: "Salesforce Update",
};
// Narrowed at start-up to the templates the backend processes (main.jsx).
export const TEMPLATE_ORDER = Object.keys(TEMPLATE_LABELS);

export const FIELD_LABELS = {
  order_number: "Order Number",
  customer_name: "Customer Name",
  service_location: "Service Location",
  service_id: "Service ID",
  product: "Product",
  ip_version: "IP Version",
  wan_ip: "WAN IPs",
  customer_wan_ip: "Customer WAN IP",
  customer_gateway_ip: "Customer Gateway IP",
  customer_lan_ip: "Customer LAN IPs",
  primary_dns: "Primary DNS",
  secondary_dns: "Secondary DNS",
  customer_commit_date: "Customer Commit Date",
  dispatch_by_date: "Dispatch by Date",
  service_commencement_date: "Service Commencement Date",
  foc_statement: "FOC Statement",
  demarcation_info: "Demarcation Info",
  ban: "BAN",
};
export const fieldLabel = (name) => FIELD_LABELS[name] || name.replaceAll("_", " ");

/** Replace internal field names (customer_lan_ip) in backend messages with their labels. */
export const humanize = (text) =>
  (text || "").replace(/\b[a-z]+(?:_[a-z]+)+\b/g, (word) => (FIELD_LABELS[word] ? FIELD_LABELS[word] : word));

export const REASON_LABELS = {
  ORDER_NOT_FOUND: { label: "Order Not Found in ServiceNow", hint: "Usually an order-form entry error (wrong or missing Lumen order id)", tone: "fall" },
  MISSING_FIELD: { label: "Missing Column in Lumen Email", hint: "A required value was not in the email", tone: "pend" },
  INVALID_FORMAT: { label: "Value Not in the Expected Format", hint: "e.g. an IP address or a date that could not be read", tone: "pend" },
  LABEL_CHANGED: { label: "Column Label Changed (Found by AI)", hint: "Lumen used a label DIA did not know; a reviewer checks the AI's value", tone: "pend" },
  LAYOUT_CHANGED: { label: "Column Label Change (Case / Position)", hint: "Every column is there, but a label's case or name, or the column order, changed", tone: "pend" },
  AI_MISMATCH: { label: "AI Read a Different Value", hint: "The AI scan and the label rules disagree; a reviewer decides", tone: "pend" },
  FIELD_MISMATCH: { label: "Value Differs from ServiceNow", hint: "The email and the order form disagree", tone: "mis" },
  SEND_ERROR: { label: "Email Could Not Be Sent", hint: "Delivery failed; check the mail connection", tone: "fall" },
  STORE_ERROR: { label: "ServiceNow or SharePoint Update Failed", hint: "The system was unreachable or rejected the update", tone: "fall" },
  SYSTEM_FILLED: { label: "Empty Value Filled from ServiceNow", hint: "DIA took the value from the order form; a reviewer only approves", tone: "pend" },
};

const fieldsFromDetail = (detail) =>
  (detail || "")
    .replace(/^missing |^not valid: |^not a valid IP address or network: /, "")
    .split(",")
    .map((name) => fieldLabel(name.trim()))
    .join(", ");

/** "Column label change: Case: …; Position: …" -> "Case sensitive / Position". */
const LAYOUT_KINDS = { Case: "Case Sensitive", Renamed: "Renamed", Position: "Position" };
const layoutKinds = (detail) =>
  [...new Set((detail || "").replace(/^Column label change:\s*/, "").split("; ").map((part) => LAYOUT_KINDS[part.split(":")[0]]).filter(Boolean))].join(" / ") ||
  "Label or Position";

const SYSTEM_SENT_DETAILS = new Set(["System has sent and updated", "Sent by system: values filled from ServiceNow"]);

/** Status badge text, tone (badge colour) and the human reason shown in tables. */
export function describeMail(mail) {
  const reason = mail.failure_reason;
  switch (mail.status) {
    case "SENT":
      // SYSTEM_SENT in backend/src/dia/history.py (and its older wording, on mails sent before it changed).
      if (SYSTEM_SENT_DETAILS.has(mail.failure_detail))
        return { label: "Sent", tone: "sent", reason: "System Has Sent and Updated" };
      return { label: "Sent", tone: "sent", reason: "Workflow Finished · Systems Updated" };
    case "SENDING":
      return { label: "Sending", tone: "pend", reason: "Being Delivered" };
    case "PENDING":
      if (reason === "MISSING_FIELD") return { label: "Pending Review", tone: "pend", reason: `Missing Column: ${fieldsFromDetail(mail.failure_detail)}` };
      if (reason === "INVALID_FORMAT") return { label: "Pending Review", tone: "pend", reason: `Check Value: ${fieldsFromDetail(mail.failure_detail)}` };
      if (reason === "LABEL_CHANGED")
        return { label: "Pending Review", tone: "pend", reason: `Label Changed: ${fieldsFromDetail((mail.failure_detail || "").replace(/^.*?:\s*/, ""))} (Found by AI)` };
      if (reason === "AI_MISMATCH")
        return { label: "Pending Review", tone: "pend", reason: `AI Read a Different Value: ${fieldsFromDetail((mail.failure_detail || "").replace(/^.*?:\s*/, ""))}` };
      if (reason === "LAYOUT_CHANGED") return { label: "Pending Review", tone: "pend", reason: `Column Label Change: ${layoutKinds(mail.failure_detail)}` };
      if (reason === "SYSTEM_FILLED")
        return { label: "Pending Review", tone: "pend", reason: `Filled from ServiceNow: ${fieldsFromDetail((mail.failure_detail || "").replace(/^.*?:\s*/, ""))} · Approve Only` };
      return { label: "Pending Review", tone: "pend", reason: "Email Ready · Waiting for Approval" };
    case "FAILED":
      if (reason === "ORDER_NOT_FOUND") return { label: "Fallout", tone: "fall", reason: "Order Not Found in ServiceNow · Support Alerted" };
      if (reason === "FIELD_MISMATCH" || reason === "MISSING_FIELD")
        return { label: "Mismatch", tone: "mis", reason: humanize(mail.failure_detail) || "Email and ServiceNow Disagree" };
      return { label: "Failed", tone: "fall", reason: humanize(mail.failure_detail) || REASON_LABELS[reason]?.label || "Failed" };
    case "CANCELLED":
      if (reason === "SUPERSEDED") return { label: "Skipped", tone: "skip", reason: mail.failure_detail || "A Higher-Level Email Was Already Sent" };
      return { label: "Skipped", tone: "skip", reason: "Already Sent for This Order" };
    case "NOT_MATCHED":
      return { label: "Skipped", tone: "skip", reason: "Not a DIA Email (Sender / Subject)" };
    case "REJECTED":
      return { label: "Rejected", tone: "skip", reason: "Rejected by a Reviewer" };
    case "CLOSED":
      return { label: "Closed", tone: "skip", reason: "Handled Manually" };
    default:
      return { label: mail.status, tone: "skip", reason: mail.failure_detail || "" };
  }
}

export const isFallout = (mail) => mail.status === "FAILED" && mail.failure_reason === "ORDER_NOT_FOUND";

/** Which button a table row gets. */
export function rowAction(mail) {
  if (isFallout(mail)) return { label: "Open & Retry", kind: "danger" };
  if (mail.status === "PENDING" || mail.status === "FAILED") return { label: "Review", kind: "primary" };
  return { label: "Inspect", kind: "" };
}

export const EVENT_LABELS = {
  READY_FOR_APPROVAL: "Brightspeed Email Prepared, Waiting for Approval",
  NEEDS_REVIEW: "Held for Review",
  FALLOUT: "Order Not Found in ServiceNow",
  PROBLEM: "Could Not Finish",
  COMPLETED: "Workflow Finished",
  SKIPPED: "Skipped",
  EMAIL_SENT: "Email Sent",
  APPROVED: "Approved",
  REJECTED: "Rejected",
  RETRY: "Retry Started",
  FIELDS_EDITED: "Values Entered by Reviewer",
  NOTE: "Note",
  AI_SCAN: "AI Scan",
  AI_AUTO_SENT: "Automatically Sent After AI Validation",
  SERVICENOW_UPDATED: "ServiceNow Order Updated",
  SHAREPOINT_UPDATED: "SharePoint Tracker Updated",
  CLOSED: "Closed as Handled Manually",
};

const pad = (n) => String(n).padStart(2, "0");
export const localDay = (date) => `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;

export function formatDateTime(value) {
  if (!value) return "–";
  const date = new Date(value);
  return `${date.toLocaleDateString("en-GB", { day: "numeric", month: "short" })} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function formatDay(day) {
  const [y, m, d] = day.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

export const formatNumber = (n) => Number(n || 0).toLocaleString("en-US");

export const RANGE_PRESETS = [
  { id: "today", label: "Today", days: 1 },
  { id: "7d", label: "Last 7 Days", days: 7 },
  { id: "30d", label: "Last 30 Days", days: 30 },
  { id: "custom", label: "Custom Range…" },
];

export function presetRange(id) {
  const preset = RANGE_PRESETS.find((p) => p.id === id);
  const end = new Date();
  const start = new Date();
  start.setDate(end.getDate() - ((preset?.days || 30) - 1));
  return { preset: id, start: localDay(start), end: localDay(end) };
}

/** Open work is shown regardless of the date range. */
export const allTime = () => ({ start: "2000-01-01", end: localDay(new Date()) });
