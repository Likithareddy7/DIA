// The email grid: search / status / template filters, one row per mail, and an action per row.

import { useEffect, useMemo, useState } from "react";
import { EmptyState, SkeletonBlock, StatusBadge } from "./common.jsx";
import { describeMail, formatDateTime, rowAction, TEMPLATE_LABELS, TEMPLATE_ORDER } from "../lib/format.js";

// "open" matches what the dashboard's By template box counts as "Open now".
const OPEN_STATUSES = new Set(["PENDING", "FAILED", "SENDING"]);
const STATUS_FILTERS = [
  { id: "", label: "All Statuses" },
  { id: "open", label: "Open Now (Needs Action)" },
  { id: "attention", label: "Review/Failures" },
  { id: "Pending Review", label: "Pending Review" },
  { id: "Fallout", label: "Fallout" },
  { id: "Mismatch", label: "Mismatch" },
  { id: "Failed", label: "Failed" },
  { id: "Sent", label: "Sent" },
  { id: "Skipped", label: "Skipped" },
  { id: "Rejected", label: "Rejected" },
  { id: "Closed", label: "Closed" },
  { id: "problems", label: "Mismatches & Errors" },
  { id: "closed-rejected", label: "Closed or Rejected" },
];

// Filters that are status groups rather than one badge (used by the dashboard's Email Outcomes box).
const GROUP_FILTERS = {
  open: (mail) => OPEN_STATUSES.has(mail.status),
  attention: (mail) => mail.status === "PENDING" || mail.status === "FAILED",
  problems: (mail) => mail.status === "FAILED" && mail.failure_reason !== "ORDER_NOT_FOUND",
  "closed-rejected": (mail) => mail.status === "CLOSED" || mail.status === "REJECTED",
};

export function toCsv(mails) {
  const header = ["Received", "Template", "Order Number", "Status", "Reason", "Subject", "Sender"];
  const rows = mails.map((m) => {
    const d = describeMail(m);
    return [m.received_at, TEMPLATE_LABELS[m.category] || "", m.order_number || "", d.label, d.reason, m.subject, m.sender];
  });
  return [header, ...rows].map((r) => r.map((v) => `"${String(v ?? "").replaceAll('"', '""')}"`).join(",")).join("\n");
}

const PAGE_SIZE = 25;

/** `preset` ({ template, status }, a new object per click) sets the filters from outside, e.g. the By template box. */
export function MailTable({ mails, loading, title = "Emails", emptyText = "No emails in this date range.", showFilters = true, footer, showServiceNow = false, id, preset }) {
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const [template, setTemplate] = useState("");
  const [page, setPage] = useState(0);

  useEffect(() => {
    if (!preset) return;
    setSearch("");
    setStatus(preset.status || "");
    setTemplate(preset.template || "");
  }, [preset]);

  const rows = useMemo(() => {
    const term = search.trim().toLowerCase();
    return (mails || [])
      .map((mail) => ({ mail, d: describeMail(mail) }))
      .filter(({ mail, d }) => !status || (GROUP_FILTERS[status] ? GROUP_FILTERS[status](mail) : d.label === status))
      .filter(({ mail }) => !template || mail.category === template)
      .filter(({ mail }) =>
        !term || [mail.order_number, mail.subject, mail.sender, mail.failure_detail].some((v) => (v || "").toLowerCase().includes(term)),
      );
  }, [mails, search, status, template]);

  useEffect(() => setPage(0), [mails, search, status, template]);
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const current = Math.min(page, pages - 1);
  const visible = rows.slice(current * PAGE_SIZE, (current + 1) * PAGE_SIZE);
  const from = rows.length ? current * PAGE_SIZE + 1 : 0;
  const to = current * PAGE_SIZE + visible.length;

  return (
    <section className="card table-card" aria-label={title} id={id}>
      <div className="table-toolbar">
        <h2 className="section-title">{title}</h2>
        {showFilters && (
          <div className="filters">
            <label className="field">
              <span>Search</span>
              <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Order No., Subject, Sender" style={{ width: 230 }} />
            </label>
            <label className="field">
              <span>Status</span>
              <select value={status} onChange={(e) => setStatus(e.target.value)}>
                {STATUS_FILTERS.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
              </select>
            </label>
            <label className="field">
              <span>Template</span>
              <select value={template} onChange={(e) => setTemplate(e.target.value)}>
                <option value="">All Templates</option>
                {TEMPLATE_ORDER.map((t) => <option key={t} value={t}>{TEMPLATE_LABELS[t]}</option>)}
              </select>
            </label>
          </div>
        )}
      </div>
      {loading && !mails ? (
        <div className="pad"><SkeletonBlock lines={5} /></div>
      ) : rows.length === 0 ? (
        <EmptyState title={mails?.length ? "No emails match these filters" : emptyText} />
      ) : (
        <div className="table-scroll">
          <table className="data-table" style={{ minWidth: 860 }}>
            <thead>
              <tr>
                <th>Received</th>
                <th>Template</th>
                <th>Order No.</th>
                <th>Status</th>
                <th>Reason</th>
                {showServiceNow && <th>ServiceNow</th>}
                <th className="right">Action</th>
              </tr>
            </thead>
            <tbody>
              {visible.map(({ mail, d }) => {
                const action = rowAction(mail);
                return (
                  <tr key={mail.message_id} className={`row-${d.tone}`}>
                    <td className="nowrap">{formatDateTime(mail.received_at)}</td>
                    <td>{TEMPLATE_LABELS[mail.category] || <span className="muted">—</span>}</td>
                    <td className="num">{mail.order_number || <span className="muted">—</span>}</td>
                    <td><StatusBadge tone={d.tone}>{d.label}</StatusBadge></td>
                    <td className={d.tone === "sent" || d.tone === "skip" ? "muted" : ""}>
                      <span className="reason" title={d.reason}>{d.reason}</span>
                    </td>
                    {showServiceNow && (
                      <td className="nowrap">
                        {mail.servicenow_updated_at
                          ? <StatusBadge tone="sent">✓ Updated {formatDateTime(mail.servicenow_updated_at)}</StatusBadge>
                          : <StatusBadge tone="fall">✗ Not Updated</StatusBadge>}
                      </td>
                    )}
                    <td className="right">
                      <a className={`btn sm ${action.kind}`} href={`#/mail/${encodeURIComponent(mail.message_id)}`}>
                        {action.label}
                      </a>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <div className="table-footer between">
        <span className="muted">
          {footer
            ? footer(rows.length)
            : `Showing ${from}–${to} of ${rows.length}${rows.length !== (mails?.length || 0) ? ` (filtered from ${mails?.length || 0})` : ""} · newest first · every email gets a status and a reason`}
        </span>
        {pages > 1 && (
          <nav className="pager" aria-label="Pages">
            <button className="btn sm" onClick={() => setPage(current - 1)} disabled={current === 0}>Previous</button>
            <span className="muted">Page {current + 1} of {pages}</span>
            <button className="btn sm" onClick={() => setPage(current + 1)} disabled={current >= pages - 1}>Next</button>
          </nav>
        )}
      </div>
    </section>
  );
}
