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
  SALESFORCE_FALLOUT: "Salesforce update",
};
// Narrowed at start-up to the templates the backend processes (main.jsx).
export const TEMPLATE_ORDER = Object.keys(TEMPLATE_LABELS);

export const FIELD_LABELS = {
  order_number: "Order number",
  customer_name: "Customer name",
  service_location: "Service location",
  service_id: "Service ID",
  product: "Product",
  ip_version: "IP version",
  wan_ip: "WAN IPs",
  customer_wan_ip: "Customer WAN IP",
  customer_gateway_ip: "Customer gateway IP",
  customer_lan_ip: "Customer LAN IPs",
  primary_dns: "Primary DNS",
  secondary_dns: "Secondary DNS",
  customer_commit_date: "Customer commit date",
  dispatch_by_date: "Dispatch by date",
  service_commencement_date: "Service commencement date",
  foc_statement: "FOC statement",
  demarcation_info: "Demarcation info",
  ban: "BAN",
};
export const fieldLabel = (name) => FIELD_LABELS[name] || name.replaceAll("_", " ");

/** Replace internal field names (customer_lan_ip) in backend messages with their labels. */
export const humanize = (text) =>
  (text || "").replace(/\b[a-z]+(?:_[a-z]+)+\b/g, (word) => (FIELD_LABELS[word] ? FIELD_LABELS[word] : word));

export const REASON_LABELS = {
  ORDER_NOT_FOUND: { label: "Order not found in ServiceNow", hint: "Usually an order-form entry error (wrong or missing Lumen order id)", tone: "fall" },
  MISSING_FIELD: { label: "Missing column in Lumen email", hint: "A required value was not in the email", tone: "pend" },
  INVALID_FORMAT: { label: "Value not in the expected format", hint: "e.g. an IP address or a date that could not be read", tone: "pend" },
  LABEL_CHANGED: { label: "Column label changed (found by AI)", hint: "Lumen used a label DIA did not know; a reviewer checks the AI's value", tone: "pend" },
  LAYOUT_CHANGED: { label: "Column label change (case / position)", hint: "Every column is there, but a label's case or name, or the column order, changed", tone: "pend" },
  AI_MISMATCH: { label: "AI read a different value", hint: "The AI scan and the label rules disagree; a reviewer decides", tone: "pend" },
  FIELD_MISMATCH: { label: "Value differs from ServiceNow", hint: "The email and the order form disagree", tone: "mis" },
  SEND_ERROR: { label: "Email could not be sent", hint: "Delivery failed; check the mail connection", tone: "fall" },
  STORE_ERROR: { label: "ServiceNow or SharePoint update failed", hint: "The system was unreachable or rejected the update", tone: "fall" },
  SYSTEM_FILLED: { label: "Blank value filled from ServiceNow", hint: "DIA took the value from the order form; a reviewer only approves", tone: "pend" },
};

const fieldsFromDetail = (detail) =>
  (detail || "")
    .replace(/^missing |^not valid: |^not a valid IP address or network: /, "")
    .split(",")
    .map((name) => fieldLabel(name.trim()))
    .join(", ");

/** "Column label change: Case: …; Position: …" -> "Case sensitive / Position". */
const LAYOUT_KINDS = { Case: "Case sensitive", Renamed: "Renamed", Position: "Position" };
const layoutKinds = (detail) =>
  [...new Set((detail || "").replace(/^Column label change:\s*/, "").split("; ").map((part) => LAYOUT_KINDS[part.split(":")[0]]).filter(Boolean))].join(" / ") ||
  "label or position";

/** Status badge text, tone (badge colour) and the human reason shown in tables. */
export function describeMail(mail) {
  const reason = mail.failure_reason;
  switch (mail.status) {
    case "SENT":
      if (mail.ai_cleared) return { label: "Sent", tone: "sent", reason: "Sent automatically · label change cleared by AI (see audit log)" };
      return { label: "Sent", tone: "sent", reason: "Workflow finished · systems updated" };
    case "SENDING":
      return { label: "Sending", tone: "pend", reason: "Being delivered" };
    case "PENDING":
      if (reason === "MISSING_FIELD") return { label: "Pending review", tone: "pend", reason: `Missing column: ${fieldsFromDetail(mail.failure_detail)}` };
      if (reason === "INVALID_FORMAT") return { label: "Pending review", tone: "pend", reason: `Check value: ${fieldsFromDetail(mail.failure_detail)}` };
      if (reason === "LABEL_CHANGED")
        return { label: "Pending review", tone: "pend", reason: `Label changed: ${fieldsFromDetail((mail.failure_detail || "").replace(/^.*?:\s*/, ""))} (found by AI)` };
      if (reason === "AI_MISMATCH")
        return { label: "Pending review", tone: "pend", reason: `AI read a different value: ${fieldsFromDetail((mail.failure_detail || "").replace(/^.*?:\s*/, ""))}` };
      if (reason === "LAYOUT_CHANGED") return { label: "Pending review", tone: "pend", reason: `Column label change: ${layoutKinds(mail.failure_detail)}` };
      if (reason === "SYSTEM_FILLED")
        return { label: "Pending review", tone: "pend", reason: `Filled from ServiceNow: ${fieldsFromDetail((mail.failure_detail || "").replace(/^.*?:\s*/, ""))} · approve only` };
      return { label: "Pending review", tone: "pend", reason: "Email ready · waiting for approval" };
    case "FAILED":
      if (reason === "ORDER_NOT_FOUND") return { label: "Fallout", tone: "fall", reason: "Order not found in ServiceNow · support alerted" };
      if (reason === "FIELD_MISMATCH" || reason === "MISSING_FIELD")
        return { label: "Mismatch", tone: "mis", reason: humanize(mail.failure_detail) || "Email and ServiceNow disagree" };
      return { label: "Failed", tone: "fall", reason: humanize(mail.failure_detail) || REASON_LABELS[reason]?.label || "Failed" };
    case "CANCELLED":
      if (reason === "SUPERSEDED") return { label: "Skipped", tone: "skip", reason: mail.failure_detail || "A higher-level email was already sent" };
      return { label: "Skipped", tone: "skip", reason: "Already sent for this order" };
    case "NOT_MATCHED":
      return { label: "Skipped", tone: "skip", reason: "Not a DIA customer email (sender / subject)" };
    case "REJECTED":
      return { label: "Rejected", tone: "skip", reason: "Rejected by a reviewer" };
    case "CLOSED":
      return { label: "Closed", tone: "skip", reason: "Handled manually" };
    default:
      return { label: mail.status, tone: "skip", reason: mail.failure_detail || "" };
  }
}

export const isFallout = (mail) => mail.status === "FAILED" && mail.failure_reason === "ORDER_NOT_FOUND";

/** Which button a table row gets. */
export function rowAction(mail) {
  if (isFallout(mail)) return { label: "Open & retry", kind: "danger" };
  if (mail.status === "PENDING" || mail.status === "FAILED") return { label: "Review", kind: "primary" };
  return { label: "Inspect", kind: "" };
}

export const EVENT_LABELS = {
  READY_FOR_APPROVAL: "Brightspeed email prepared, waiting for approval",
  NEEDS_REVIEW: "Held for review",
  FALLOUT: "Order not found in ServiceNow",
  PROBLEM: "Could not finish",
  COMPLETED: "Workflow finished",
  SKIPPED: "Skipped",
  EMAIL_SENT: "Email sent",
  APPROVED: "Approved",
  REJECTED: "Rejected",
  RETRY: "Retry started",
  FIELDS_EDITED: "Values entered by reviewer",
  NOTE: "Note",
  AI_SCAN: "AI scan",
  SERVICENOW_UPDATED: "ServiceNow order updated",
  AI_CLEARED: "Done by AI · sent without a reviewer",
  CLOSED: "Closed as handled manually",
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
  { id: "7d", label: "Last 7 days", days: 7 },
  { id: "30d", label: "Last 30 days", days: 30 },
  { id: "custom", label: "Custom range…" },
];

/** A custom date range may span at most this many days (the backend checks the same limit). */
export const MAX_RANGE_DAYS = 90;

/** Days from start to end, both included ("2026-01-01", "2026-01-01" -> 1). */
export function rangeDays(start, end) {
  const toUtc = (day) => {
    const [y, m, d] = day.split("-").map(Number);
    return Date.UTC(y, m - 1, d);
  };
  return Math.round((toUtc(end) - toUtc(start)) / 86400000) + 1;
}

export function presetRange(id) {
  const preset = RANGE_PRESETS.find((p) => p.id === id);
  const end = new Date();
  const start = new Date();
  start.setDate(end.getDate() - ((preset?.days || 30) - 1));
  return { preset: id, start: localDay(start), end: localDay(end) };
}

/** Open work is shown regardless of the date range. */
export const allTime = () => ({ start: "2000-01-01", end: localDay(new Date()) });
