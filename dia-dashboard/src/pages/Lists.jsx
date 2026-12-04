// Work queues, Systems and Settings pages.

import { useMemo, useState } from "react";
import { api } from "../api.js";
import { DateRangePicker } from "../components/DateRangePicker.jsx";
import { EmailFrame, EmptyState, ErrorBanner, SkeletonBlock, StatusBadge } from "../components/common.jsx";
import { MailTable } from "../components/MailTable.jsx";
import { allTime, EVENT_LABELS, formatDateTime, humanize, isFallout, TEMPLATE_LABELS } from "../lib/format.js";
import { useAsync } from "../lib/useAsync.js";

function PageHeader({ title, subtitle, children }) {
  return (
    <header className="page-header">
      <div>
        <h1>{title}</h1>
        {subtitle && <p className="muted">{subtitle}</p>}
      </div>
      {children && <div className="header-actions">{children}</div>}
    </header>
  );
}

export function ReviewQueue({ refreshKey }) {
  // Everything a person has to act on, except fallouts (they have their own queue).
  const mails = useAsync(async () => {
    const [pending, failed] = await Promise.all([
      api.mails(allTime(), { status: "PENDING" }),
      api.mails(allTime(), { status: "FAILED" }),
    ]);
    return [...pending, ...failed.filter((m) => !isFallout(m))].sort((a, b) => b.received_at.localeCompare(a.received_at));
  }, [refreshKey]);
  const list = mails.data || [];
  const ready = list.filter((m) => m.can_approve).length;
  return (
    <>
      <PageHeader title="Review queue" subtitle={`All open items, whatever their date · ${ready} ready to approve · ${list.length - ready} need a fix or a check`} />
      <ErrorBanner error={mails.error} onRetry={mails.reload} />
      <MailTable mails={mails.data} loading={mails.loading} title="Waiting for a reviewer" emptyText="Nothing is waiting for review." />
    </>
  );
}

export function Fallouts({ refreshKey }) {
  const mails = useAsync(() => api.mails(allTime(), { status: "FAILED" }), [refreshKey]);
  const fallouts = useMemo(() => (mails.data || []).filter(isFallout), [mails.data]);
  return (
    <>
      <PageHeader title="Fallouts" subtitle="Orders that could not be found in ServiceNow. Fix the order form, then retry." />
      <ErrorBanner error={mails.error} onRetry={mails.reload} />
      <MailTable mails={mails.data ? fallouts : null} loading={mails.loading} title="Open fallouts" emptyText="No open fallouts." showFilters={false}
        footer={(n) => `${n} open fallout${n === 1 ? "" : "s"}, whatever their date`} />
    </>
  );
}

export function SentEmails({ range, setRange }) {
  const mails = useAsync(() => api.mails(range, { status: "SENT" }), [range.start, range.end]);
  return (
    <>
      <PageHeader title="Sent emails" subtitle="Workflows that finished. Inspect shows exactly what went out.">
        <DateRangePicker range={range} onChange={setRange} />
      </PageHeader>
      <ErrorBanner error={mails.error} onRetry={mails.reload} />
      <MailTable mails={mails.data} loading={mails.loading} title="Sent" emptyText="No emails were sent in this date range." showServiceNow />
    </>
  );
}

export function ServiceNowChecks({ range, setRange }) {
  const rows = useAsync(() => api.comparisons(range), [range.start, range.end]);
  return (
    <>
      <PageHeader title="ServiceNow checks" subtitle="Values in Lumen emails compared with the DIA order form, before anything is sent.">
        <DateRangePicker range={range} onChange={setRange} />
      </PageHeader>
      <ErrorBanner error={rows.error} onRetry={rows.reload} />
      <section className="card table-card">
        {rows.loading && !rows.data ? <div className="pad"><SkeletonBlock lines={5} /></div> : !rows.data?.length ? (
          <EmptyState title="No comparisons in this date range" description="Comparisons are made for templates that check values against ServiceNow (IP Config)." />
        ) : (
          <div className="table-scroll">
            <table className="data-table" style={{ minWidth: 860 }}>
              <thead><tr><th>Received</th><th>Email</th><th>Field</th><th>In the email</th><th>In ServiceNow</th><th>Result</th></tr></thead>
              <tbody>
                {rows.data.map((r) => (
                  <tr key={`${r.message_id}-${r.field}`} className={r.result === "MATCH" ? "" : "row-mis"}>
                    <td className="nowrap">{formatDateTime(r.received_at)}</td>
                    <td><a href={`#/mail/${encodeURIComponent(r.message_id)}`} className="reason" title={r.subject}>{r.subject}</a></td>
                    <td>{r.label}<div className="muted small">{r.servicenow_column}</div></td>
                    <td className="num">{r.mail_value || <span className="muted">—</span>}</td>
                    <td className="num">{r.servicenow_value || <span className="muted">blank</span>}</td>
                    <td><StatusBadge tone={r.result === "MATCH" ? "sent" : r.result === "MISSING" ? "info" : "mis"}>{r.result === "MATCH" ? "Match" : r.result === "MISSING" ? "Blank in ServiceNow · Lumen value used" : "Differs"}</StatusBadge></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}

const flagText = (value) => {
  if (value === true || value === "true" || value === 1) return <StatusBadge tone="sent">Sent</StatusBadge>;
  if (!value) return <span className="muted">—</span>;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : formatDateTime(value);
};

export function SharePointTracker() {
  const data = useAsync(() => api.sharepoint(), []);
  const d = data.data;
  return (
    <>
      <PageHeader title="SharePoint tracker" subtitle={d ? `List “${d.list || "mock"}” · ${d.mode === "live" ? "live SharePoint" : "mock data"} · one row per order; a ticked flag means that email was already sent` : "Loading…"} />
      <ErrorBanner error={data.error} onRetry={data.reload} />
      <section className="card table-card">
        {!d ? <div className="pad"><SkeletonBlock lines={5} /></div> : !d.rows.length ? <EmptyState title="The list is empty" /> : (
          <div className="table-scroll">
            <table className="data-table" style={{ minWidth: 1100 }}>
              <thead><tr><th>ID</th>{d.columns.map((c) => <th key={c}>{c === "Title" ? "Order no." : c}</th>)}</tr></thead>
              <tbody>
                {d.rows.map((row) => (
                  <tr key={row.ID}>
                    <td className="num">{row.ID}</td>
                    {d.columns.map((c) => <td key={c} className="nowrap">{c === "Title" ? row[c] : flagText(row[c])}</td>)}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}

export function Templates() {
  const data = useAsync(() => api.templates(), []);
  const [selected, setSelected] = useState(null);
  const list = data.data || [];
  const current = list.find((t) => t.name === selected) || list[0];
  return (
    <>
      <PageHeader title="Email templates" subtitle="The approved Brightspeed templates. Values in @{…} are filled from the Lumen email and ServiceNow." />
      <ErrorBanner error={data.error} onRetry={data.reload} />
      <div className="templates-layout">
        <nav className="card template-list" aria-label="Templates">
          {list.map((t) => (
            <button key={t.name} className={`list-button ${current?.name === t.name ? "active" : ""}`} onClick={() => setSelected(t.name)}>
              <span>{TEMPLATE_LABELS[t.route] === "Salesforce update" ? "Fallout alert (internal)" : TEMPLATE_LABELS[t.route]}</span>
              <span className="muted small">{t.name}</span>
            </button>
          ))}
          {!list.length && <div className="pad"><SkeletonBlock lines={6} /></div>}
        </nav>
        <section className="card table-card grow">
          {current ? <EmailFrame html={current.html} title={current.name} height={680} /> : <div className="pad"><SkeletonBlock lines={10} /></div>}
        </section>
      </div>
    </>
  );
}

export function AuditLog({ range, setRange }) {
  const rows = useAsync(() => api.events(range), [range.start, range.end]);
  const [kind, setKind] = useState("");
  const [limit, setLimit] = useState(50);
  const matching = (rows.data || []).filter((r) => !kind || r.kind === kind);
  const shown = matching.slice(0, limit);
  return (
    <>
      <PageHeader title="Audit log" subtitle="Everything DIA and reviewers did, newest first (up to 500 entries).">
        <DateRangePicker range={range} onChange={setRange} />
      </PageHeader>
      <ErrorBanner error={rows.error} onRetry={rows.reload} />
      <section className="card table-card">
        <div className="table-toolbar">
          <h2 className="section-title">Events</h2>
          <label className="field">
            <span>Event</span>
            <select value={kind} onChange={(e) => { setKind(e.target.value); setLimit(50); }}>
              <option value="">All events</option>
              {Object.entries(EVENT_LABELS).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
            </select>
          </label>
        </div>
        {rows.loading && !rows.data ? <div className="pad"><SkeletonBlock lines={6} /></div> : !shown.length ? <EmptyState title="No events in this date range" /> : (
          <div className="table-scroll">
            <table className="data-table" style={{ minWidth: 900 }}>
              <thead><tr><th>Time</th><th>Order no.</th><th>Template</th><th>Event</th><th>Detail</th><th /></tr></thead>
              <tbody>
                {shown.map((r) => (
                  <tr key={r.id}>
                    <td className="nowrap">{formatDateTime(r.at)}</td>
                    <td className="num nowrap">{r.order_number || <span className="muted">—</span>}</td>
                    <td>{TEMPLATE_LABELS[r.category] || <span className="muted">—</span>}</td>
                    <td className="nowrap">{EVENT_LABELS[r.kind] || r.kind}</td>
                    <td className="muted"><span className="reason" style={{ maxWidth: 340 }} title={humanize(r.detail)}>{["READY_FOR_APPROVAL", "COMPLETED"].includes(r.kind) ? "—" : humanize(r.detail) || "—"}</span></td>
                    <td className="right"><a className="btn sm" href={`#/mail/${encodeURIComponent(r.message_id)}`}>Open email</a></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {matching.length > 0 && (
          <div className="table-footer between">
            <span className="muted">Showing {shown.length} of {matching.length}</span>
            {matching.length > shown.length && <button className="btn sm" onClick={() => setLimit(limit + 50)}>Show 50 more</button>}
          </div>
        )}
      </section>
    </>
  );
}
