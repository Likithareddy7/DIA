// Thin client for the DIA backend. Vite proxies /api to http://127.0.0.1:8000 in development.
// VITE_API_BASE_URL (set when building) points the dashboard at a backend on another address, for example
// https://<domain>/be. Empty (the default) keeps the calls on the dashboard's own address (/api/...).
export const API_BASE = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/+$/, "");

async function request(path, init) {
  const response = await fetch(API_BASE + path, {
    ...init,
    headers: init?.body ? { "Content-Type": "application/json", ...init?.headers } : init?.headers,
  });
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = body?.detail;
    const message = Array.isArray(detail) ? detail.map((d) => d.msg).join("; ") : detail;
    throw new Error(message || `Request failed with status ${response.status}`);
  }
  return body;
}

const qs = (params) =>
  new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== "")).toString();

const post = (path, body) => request(path, { method: "POST", body: body ? JSON.stringify(body) : undefined });
const id = (messageId) => encodeURIComponent(messageId);

export const api = {
  overview: (range) => request(`/api/overview?${qs({ start_date: range.start, end_date: range.end })}`),
  mails: (range, filters = {}) =>
    request(`/api/mails?${qs({ start_date: range.start, end_date: range.end, ...filters })}`),
  mail: (messageId) => request(`/api/mails/${id(messageId)}`),
  servicenow: (messageId) => request(`/api/mails/${id(messageId)}/servicenow`),
  sentEmail: (emailId) => request(`/api/sent-emails/${emailId}`),
  events: (range) => request(`/api/events?${qs({ start_date: range.start, end_date: range.end })}`),
  comparisons: (range) => request(`/api/comparisons?${qs({ start_date: range.start, end_date: range.end })}`),
  sharepoint: () => request("/api/sharepoint"),
  templates: () => request("/api/templates"),
  runPipeline: () => post("/api/pipeline/run"),
  approve: (messageId) => post(`/api/mails/${id(messageId)}/approve`),
  send: (messageId) => post(`/api/mails/${id(messageId)}/send`),
  reject: (messageId) => post(`/api/mails/${id(messageId)}/reject`),
  retry: (messageId) => post(`/api/mails/${id(messageId)}/retry`),
  saveFields: (messageId, values) => post(`/api/mails/${id(messageId)}/fields`, { values }),
  addNote: (messageId, text) => post(`/api/mails/${id(messageId)}/notes`, { text }),
  close: (messageId, text) => post(`/api/mails/${id(messageId)}/close`, { text }),
};
