import { useState } from "react";
import { api } from "../api.js";
import { DateRangePicker } from "../components/DateRangePicker.jsx";
import { ErrorBanner, MetricCard, SkeletonBlock, StatusBadge } from "../components/common.jsx";
import { DownloadIcon, PlayIcon } from "../components/icons.jsx";
import { MailTable, toCsv } from "../components/MailTable.jsx";
import { useToast } from "../components/ToastProvider.jsx";
import { formatDateTime, formatNumber, REASON_LABELS, TEMPLATE_LABELS, TEMPLATE_ORDER } from "../lib/format.js";
import { useAsync } from "../lib/useAsync.js";

const TONE_COLOR = { fall: "#DC2626", pend: "#F59E0B", mis: "#7C3AED" };

function StatusStrip({ system }) {
  if (!system) return null;
  const run = system.last_run;
  const ok = system.last_successful_run;
  const items = [
    ["Mailbox", system.mailbox.reachable ? "connected" : "not reachable", system.mailbox.reachable],
    ["ServiceNow", system.servicenow.mode === "live" ? "live" : "mock data", true],
    ["SharePoint", system.sharepoint.mode === "live" ? "live" : "mock data", true],
    system.ai?.enabled
      ? system.ai.check === "key"
        ? ["AI scan", system.ai.reachable ? `${system.ai.model} · key set` : `${system.ai.model} · no API key in .env`, system.ai.reachable]
        : ["AI scan", system.ai.reachable ? `${system.ai.model} ready` : `${system.ai.model} not reachable`, system.ai.reachable]
      : ["AI scan", "off", null],
  ];
  return (
    <section className="status-strip" aria-label="System status">
      {items.map(([name, text, good]) => (
        <span key={name} className="status-item">
          <span className={`dot ${good === null ? "off" : good ? "ok" : "bad"}`} aria-hidden="true" />
          {name}: {text}
        </span>
      ))}
      {run?.error && <span className="status-item bad-text">Last run failed: {run.error}</span>}
      <span className="muted push-right">
        {ok ? `Last successful run ${formatDateTime(ok.finished_at)}` : "No successful run yet"}
      </span>
    </section>
  );
}

function Reasons({ reasons }) {
  const top = Math.max(1, ...reasons.map((r) => r.count));
  return (
    <section className="card pad-lg stack" aria-label="Why emails needed attention">
      <h2 className="section-title">Why emails needed attention</h2>
      {reasons.length === 0 && <p className="muted">Nothing needed attention in this date range.</p>}
      {reasons.map((r) => {
        const info = REASON_LABELS[r.reason] || { label: r.reason, hint: "", tone: "pend" };
        return (
          <div key={r.reason} className="reason-row">
            <div className="reason-head"><span>{info.label}</span><strong className="num">{formatNumber(r.count)}</strong></div>
            <div className="bar-track"><div className="bar-fill" style={{ width: `${(r.count / top) * 100}%`, background: TONE_COLOR[info.tone] }} /></div>
            {info.hint && <div className="muted small">{info.hint}</div>}
          </div>
        );
      })}
    </section>
  );
}

/** A count that opens its emails: the email itself when there is one, else the email table filtered to them. */
function CountLink({ count, label, onPick, children }) {
  if (!count) return <span className="muted">0</span>;
  return (
    <button type="button" className="count-link" onClick={onPick} title={count === 1 ? `Open this ${label} email` : `Show these ${count} ${label} emails`}>
      {children}
    </button>
  );
}

function ByTemplate({ templates, onPick }) {
  const byRoute = Object.fromEntries(templates.map((t) => [t.category, t]));
  return (
    <section className="card table-card" aria-label="By template">
      <h2 className="section-title pad-title">By template</h2>
      <table className="data-table">
        <thead><tr><th>Template</th><th className="right">Received</th><th className="right">Open now</th></tr></thead>
        <tbody>
          {TEMPLATE_ORDER.filter((r) => r !== "SALESFORCE_FALLOUT" || byRoute[r]).map((route) => {
            const t = byRoute[route] || { received: 0, open: 0 };
            const name = TEMPLATE_LABELS[route];
            return (
              <tr key={route}>
                <td>{name}</td>
                <td className="right num">
                  <CountLink count={t.received} label={name} onPick={() => onPick(route, false)}>{formatNumber(t.received)}</CountLink>
                </td>
                <td className="right">
                  <CountLink count={t.open} label={`open ${name}`} onPick={() => onPick(route, true)}><StatusBadge tone="pend">{t.open}</StatusBadge></CountLink>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="muted small pad-title">Click a number to open those emails.</p>
    </section>
  );
}

const OPEN_STATUSES = new Set(["PENDING", "FAILED", "SENDING"]);

export function Dashboard({ range, setRange, onChanged }) {
  const { showToast } = useToast();
  const [running, setRunning] = useState(false);
  const [tablePreset, setTablePreset] = useState(null);
  const overview = useAsync(() => api.overview(range), [range.start, range.end]);
  const mails = useAsync(() => api.mails(range), [range.start, range.end]);
  const o = overview.data;
  const t = o?.totals;

  async function runNow() {
    setRunning(true);
    try {
      const result = await api.runPipeline();
      const b = result.by_status || {};
      const arrived = result.delivered ? `${result.delivered} Lumen email${result.delivered === 1 ? "" : "s"} delivered · ` : "";
      const ignored = result.ignored ? ` · ${result.ignored} other template${result.ignored === 1 ? "" : "s"} ignored` : "";
      showToast(`${arrived}Checked the inbox: ${result.fetched - result.duplicates - (result.ignored || 0)} new · ${b.SENT || 0} sent automatically · ${b.PENDING || 0} to review · ${b.FAILED || 0} failed${ignored}`);
      await Promise.all([overview.reload(), mails.reload()]);
      onChanged();
    } catch (error) {
      showToast(`Run failed: ${error.message}`, "error");
      overview.reload();
    } finally {
      setRunning(false);
    }
  }

  function exportCsv() {
    const blob = new Blob([toCsv(mails.data || [])], { type: "text/csv" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `dia-customer-emails-${range.start}-to-${range.end}.csv`;
    link.click();
    URL.revokeObjectURL(link.href);
  }

  // By template: one email opens directly; several filter the email table below to exactly those emails.
  function pickTemplate(template, openOnly) {
    const matching = (mails.data || []).filter((m) => m.category === template && (!openOnly || OPEN_STATUSES.has(m.status)));
    if (matching.length === 1) {
      window.location.hash = `#/mail/${encodeURIComponent(matching[0].message_id)}`;
      return;
    }
    setTablePreset({ template, status: openOnly ? "open" : "" });
    document.getElementById("dashboard-emails")?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  const lastRun = o?.system?.last_run;
  return (
    <>
      <header className="page-header">
        <div>
          <h1>DIA Customer Emails</h1>
          <p className="muted">
            Inbox: {o?.system?.mailbox.address || "…"} · {lastRun ? `last run ${formatDateTime(lastRun.finished_at)}` : "not run yet"}
          </p>
        </div>
        <div className="header-actions">
          <DateRangePicker range={range} onChange={setRange} />
          <button className="btn" onClick={exportCsv} disabled={!mails.data?.length}><DownloadIcon size={15} />Export</button>
          <button className="btn primary" onClick={runNow} disabled={running}><PlayIcon size={14} />{running ? "Checking…" : "Run now"}</button>
        </div>
      </header>

      <ErrorBanner error={overview.error || mails.error} onRetry={() => { overview.reload(); mails.reload(); }} />
      <StatusStrip system={o?.system} />

      <section className="metric-cards" aria-label="Totals for the date range">
        {!t ? (
          Array.from({ length: 6 }).map((_, i) => <div key={i} className="metric-card"><SkeletonBlock lines={2} /></div>)
        ) : (
          <>
            <MetricCard label="Received" value={formatNumber(t.received)} sub={range.preset === "30d" ? "Last 30 days" : "In this date range"} />
            <MetricCard label="Sent to customer" value={formatNumber(t.sent)} tone="green" sub={t.received ? `${Math.round((t.sent / t.received) * 100)}% of received` : "—"} />
            <MetricCard
              label="Not sent"
              value={formatNumber(t.not_sent)}
              tone="red"
              sub={<><span className="split-amber">{formatNumber(t.review_open)} pending review</span> · <span className="split-red">{formatNumber(t.fallouts_open)} fallout</span></>}
            />
            <MetricCard label="Pending review" value={formatNumber(t.pending)} tone="amber" sub={`${t.pending_fix} need a fix · ${t.pending - t.pending_fix} ready to approve`} />
            <MetricCard label="Fallouts" value={formatNumber(t.fallouts)} tone="red" sub={`${t.fallouts_open} still open`} />
            <MetricCard label="Skipped" value={formatNumber(t.skipped)} tone="gray" sub="Not DIA / already sent / superseded" />
          </>
        )}
      </section>

      <div className="grid-2">
        {o ? <Reasons reasons={o.reasons} /> : <div className="card pad-lg"><SkeletonBlock lines={6} /></div>}
        {o ? <ByTemplate templates={o.templates} onPick={pickTemplate} /> : <div className="card pad-lg"><SkeletonBlock lines={6} /></div>}
      </div>

      <MailTable mails={mails.data} loading={mails.loading} id="dashboard-emails" preset={tablePreset} />
    </>
  );
}
