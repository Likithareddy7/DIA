import { useState } from "react";
import { api } from "../api.js";
import { DateRangePicker } from "../components/DateRangePicker.jsx";
import { ErrorBanner, MetricCard, SkeletonBlock, StatusBadge } from "../components/common.jsx";
import { ChevronIcon, DownloadIcon, PlayIcon } from "../components/icons.jsx";
import { MailTable, toCsv } from "../components/MailTable.jsx";
import { useToast } from "../components/ToastProvider.jsx";
import { formatDateTime, formatNumber, REASON_LABELS, TEMPLATE_LABELS, TEMPLATE_ORDER } from "../lib/format.js";
import { useAsync } from "../lib/useAsync.js";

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
        ? ["AI Scan", system.ai.reachable ? `${system.ai.model} · key set` : `${system.ai.model} · no API key in .env`, system.ai.reachable]
        : ["AI Scan", system.ai.reachable ? `${system.ai.model} ready` : `${system.ai.model} not reachable`, system.ai.reachable]
      : ["AI Scan", "off", null],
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
        {ok ? `Last Successful Run ${formatDateTime(ok.finished_at)}` : "No Successful Run Yet"}
      </span>
    </section>
  );
}

/** Where each email in the date range stands now. Counts open the email table filtered to those emails. */
function outcomeGroups(mails) {
  const groups = { sent: [], skipped: [], closed: [], pending: [], fallouts: [], problems: [], sending: [] };
  for (const m of mails) {
    if (m.status === "SENT") groups.sent.push(m);
    else if (m.status === "CANCELLED" || m.status === "NOT_MATCHED") groups.skipped.push(m);
    else if (m.status === "CLOSED" || m.status === "REJECTED") groups.closed.push(m);
    else if (m.status === "PENDING") groups.pending.push(m);
    else if (m.status === "FAILED" && m.failure_reason === "ORDER_NOT_FOUND") groups.fallouts.push(m);
    else if (m.status === "FAILED") groups.problems.push(m);
    else groups.sending.push(m);
  }
  return groups;
}

/** Why the emails in a group are waiting, most common first. */
function reasonCounts(mails) {
  const counts = new Map();
  for (const m of mails) {
    const label = m.failure_reason ? REASON_LABELS[m.failure_reason]?.label || m.failure_reason : "Ready to Approve";
    counts.set(label, (counts.get(label) || 0) + 1);
  }
  return [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
}

/** One outcome: label and count, then a bar in the outcome's colour (its share of all received emails). */
function OutcomeRow({ tone, label, count, total, filter, onPick, level = 0, open, onToggle, strong, noBar, children }) {
  const width = total ? (count / total) * 100 : 0;
  return (
    <>
      <div className={`outcome-item level-${level}`}>
        <div className="reason-head">
          <span className="outcome-label">
            {onToggle && (
              <button type="button" className={`outcome-toggle${open ? " open" : ""}`} onClick={onToggle} disabled={!count}
                      aria-expanded={open} aria-label={`${open ? "Hide" : "Show"} ${label} breakdown`}>
                <ChevronIcon size={13} strokeWidth={2.2} />
              </button>
            )}
            <span className={strong ? "strong" : ""}>{label}</span>
          </span>
          {count ? <button type="button" className="count-link num strong" onClick={() => onPick(filter)} title={`Show these ${count} emails`}>{formatNumber(count)}</button>
                 : <strong className="num muted">0</strong>}
        </div>
        {!noBar && (
          <div className="bar-track">
            <div className={`bar-fill outcome-fill ${tone}`} style={{ width: `${width}%`, display: count ? "block" : "none" }} />
          </div>
        )}
      </div>
      {open && children}
    </>
  );
}

function ReasonList({ mails }) {
  return reasonCounts(mails).map(([label, count]) => (
    <div key={label} className="outcome-reason">
      <span>{label}</span>
      <span className="num">{formatNumber(count)}</span>
    </div>
  ));
}

function Outcomes({ mails, onPick }) {
  const [open, setOpen] = useState({ attention: false, pending: false, fallouts: false, problems: false });
  const toggle = (key) => () => setOpen((o) => ({ ...o, [key]: !o[key] }));
  const g = outcomeGroups(mails);
  const total = mails.length;
  const attention = g.pending.length + g.fallouts.length + g.problems.length;
  const row = { total, onPick };
  return (
    <section className="card pad-lg stack" aria-label="Email Outcomes">
      <div className="outcome-head">
        <h2 className="section-title">Email Outcomes</h2>
        <span className="muted small">{formatNumber(total)} received</span>
      </div>
      {total === 0 ? <p className="muted">No emails in this date range.</p> : (
        <>
          <OutcomeRow {...row} tone="sent" label="Sent" count={g.sent.length} filter="Sent" />
          <OutcomeRow {...row} tone="fall" label="Review/Failures" count={attention} filter="attention" strong noBar
                      open={open.attention} onToggle={toggle("attention")}>
            <div className="outcome-children">
              <OutcomeRow {...row} level={1} tone="pend" label="Pending Review" count={g.pending.length} filter="Pending Review"
                          open={open.pending} onToggle={toggle("pending")}>
                <ReasonList mails={g.pending} />
              </OutcomeRow>
              <OutcomeRow {...row} level={1} tone="fall" label="Fallouts" count={g.fallouts.length} filter="Fallout"
                          open={open.fallouts} onToggle={toggle("fallouts")}>
                <ReasonList mails={g.fallouts} />
              </OutcomeRow>
              {g.problems.length > 0 && (
                <OutcomeRow {...row} level={1} tone="mis" label="Mismatches & Errors" count={g.problems.length} filter="problems"
                            open={open.problems} onToggle={toggle("problems")}>
                  <ReasonList mails={g.problems} />
                </OutcomeRow>
              )}
            </div>
          </OutcomeRow>
          <OutcomeRow {...row} tone="skip" label="Skipped" count={g.skipped.length} filter="Skipped" />
          {g.closed.length > 0 && <OutcomeRow {...row} tone="skip" label="Closed or Rejected" count={g.closed.length} filter="closed-rejected" />}
          {g.sending.length > 0 && <OutcomeRow {...row} tone="skip" label="Sending" count={g.sending.length} filter="Sending" />}
        </>
      )}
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
      <h2 className="section-title pad-title">By Template</h2>
      <table className="data-table">
        <thead><tr><th>Template</th><th className="right">Received</th><th className="right">Open Now</th></tr></thead>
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
      showToast(`${arrived}Checked the inbox: ${result.fetched - result.duplicates - (result.ignored || 0)} new · ${b.PENDING || 0} to review · ${b.FAILED || 0} failed${ignored}`);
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
    link.download = `dia-emails-${range.start}-to-${range.end}.csv`;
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

  // Email Outcomes: a count filters the email table below to those emails.
  function pickStatus(status) {
    setTablePreset({ template: "", status });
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
          <button className="btn primary" onClick={runNow} disabled={running}><PlayIcon size={14} />{running ? "Checking…" : "Run Now"}</button>
        </div>
      </header>

      <ErrorBanner error={overview.error || mails.error} onRetry={() => { overview.reload(); mails.reload(); }} />
      <StatusStrip system={o?.system} />

      <section className="metric-cards" aria-label="Totals for the date range">
        {!t ? (
          Array.from({ length: 5 }).map((_, i) => <div key={i} className="metric-card"><SkeletonBlock lines={2} /></div>)
        ) : (
          <>
            <MetricCard label="Received" value={formatNumber(t.received)} sub={range.preset === "30d" ? "Last 30 Days" : "In This Date Range"} />
            <MetricCard label="Sent to Customer" value={formatNumber(t.sent)} tone="green" sub={t.received ? `${Math.round((t.sent / t.received) * 100)}% of received` : "—"} />
            <MetricCard label="Pending Review" value={formatNumber(t.pending)} tone="amber" sub={`${t.pending_fix} need a fix · ${t.pending - t.pending_fix} ready to approve`} />
            <MetricCard label="Fallouts" value={formatNumber(t.fallouts)} tone="red" sub={`${t.fallouts_open} still open`} />
            <MetricCard label="Skipped" value={formatNumber(t.skipped)} tone="gray" sub="Not DIA / already sent / superseded" />
          </>
        )}
      </section>

      <div className="grid-2">
        {mails.data ? <Outcomes mails={mails.data} onPick={pickStatus} /> : <div className="card pad-lg"><SkeletonBlock lines={6} /></div>}
        {o ? <ByTemplate templates={o.templates} onPick={pickTemplate} /> : <div className="card pad-lg"><SkeletonBlock lines={6} /></div>}
      </div>

      <MailTable mails={mails.data} loading={mails.loading} id="dashboard-emails" preset={tablePreset} />
    </>
  );
}
