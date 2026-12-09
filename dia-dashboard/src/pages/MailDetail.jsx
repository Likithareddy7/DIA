// One mail: the review window (Lumen email next to the Brightspeed email), the inspect view for
// finished mails, and the fallout view (order not found -> fix -> retry).

import { useEffect, useState } from "react";
import { api } from "../api.js";
import { ConfirmModal, EmailFrame, ErrorBanner, SkeletonBlock, StatusBadge, Stepper } from "../components/common.jsx";
import { AlertIcon, CheckIcon, DatabaseIcon, EditIcon, MailIcon, NoteIcon, RefreshIcon, SearchMinusIcon, SendIcon, SparkIcon, XIcon } from "../components/icons.jsx";
import { useToast } from "../components/ToastProvider.jsx";
import { describeMail, EVENT_LABELS, fieldLabel, formatDateTime, humanize, isFallout, TEMPLATE_LABELS } from "../lib/format.js";
import { useAsync } from "../lib/useAsync.js";

const LONG_FIELDS = new Set(["foc_statement", "demarcation_info"]);

export function MailDetail({ messageId, onChanged }) {
  const { data: mail, error, loading, reload } = useAsync(() => api.mail(messageId), [messageId]);
  const refresh = async () => {
    await reload();
    onChanged();
  };

  if (loading && !mail) return <div className="card pad-lg"><SkeletonBlock lines={8} /></div>;
  if (error && !mail) {
    return (
      <>
        <BackLink />
        <ErrorBanner error={error} onRetry={reload} />
      </>
    );
  }
  return isFallout(mail) ? <FalloutView mail={mail} refresh={refresh} /> : <ReviewView mail={mail} refresh={refresh} />;
}

function BackLink() {
  return <a href="#/" className="back-link">← Back to Emails</a>;
}

function Header({ mail, actions }) {
  const d = describeMail(mail);
  const template = TEMPLATE_LABELS[mail.category] || "Email";
  return (
    <header className="page-header">
      <div className="stack-sm">
        <BackLink />
        <div className="title-row">
          <h1 className="h1-sm">{template}{mail.order_number ? ` · Lumen Order ${mail.order_number}` : ""}</h1>
          <StatusBadge tone={d.tone}>{d.label}{mail.status === "PENDING" || mail.status === "FAILED" ? ` · ${d.reason}` : ""}</StatusBadge>
        </div>
        <p className="muted">
          Received {formatDateTime(mail.received_at)} from {mail.sender} · Subject: {mail.subject}
        </p>
      </div>
      <div className="header-actions">{actions}</div>
    </header>
  );
}

// ---------------------------------------------------------------- review / inspect

function ReviewView({ mail, refresh }) {
  const { showToast } = useToast();
  const [modal, setModal] = useState(null);
  const [busy, setBusy] = useState(false);
  const pending = mail.status === "PENDING";
  const draft = mail.draft;
  const ai = mail.parsed?.ai;

  async function act(fn, success) {
    setBusy(true);
    try {
      const message = await fn();
      showToast(message || success);
      setModal(null);
      await refresh();
    } catch (error) {
      showToast(error.message, "error");
    } finally {
      setBusy(false);
    }
  }

  const approve = () =>
    act(async () => {
      await api.approve(mail.message_id);
      const result = await api.send(mail.message_id);
      if (result.status === "SENT") return `${TEMPLATE_LABELS[mail.category] || "Email"} sent for order ${mail.order_number}`;
      if (result.status === "CANCELLED")
        return result.failure_reason === "SUPERSEDED" ? `Not sent: ${result.failure_detail}` : "Not sent: this email was already sent for the order";
      throw new Error(`Not sent: ${result.failure_detail || result.status}`);
    });

  const actions = (
    <>
      {pending && <button className="btn danger" onClick={() => setModal("reject")}>Reject</button>}
      {mail.status === "FAILED" && mail.can_close && <button className="btn" onClick={() => setModal("close")}>Close as Handled Manually</button>}
      {mail.can_retry && <button className="btn" onClick={() => setModal("retry")}><RefreshIcon size={15} />Retry</button>}
      {pending && (
        <button className="btn primary" disabled={!mail.can_approve} aria-describedby={mail.can_approve ? undefined : "approve-why"} onClick={() => setModal("approve")}>
          <SendIcon size={15} />Approve &amp; Send
        </button>
      )}
    </>
  );

  return (
    <>
      <Header mail={mail} actions={actions} />
      {pending && !mail.can_approve && (
        <p id="approve-why" className="callout warn">
          Approve &amp; send stays disabled until every required value is filled in below. Nothing is guessed: enter the value from the
          DIA order form or ask Lumen, then save to rebuild the Brightspeed email.
          {ai?.error && <> The AI scan could not help: {ai.error}.</>}
          {ai && !ai.error && <> The AI scan did not find it in the email either.</>}
        </p>
      )}
      {pending && mail.layout_changes?.length > 0 && (
        <div className="callout info">
          The Lumen email has every column, but not in the expected layout. Check the values below before approving:
          <ul>
            {mail.layout_changes.map((issue) => (
              <li key={issue}>{issue}</li>
            ))}
          </ul>
        </div>
      )}
      {pending && mail.system_fields?.length > 0 && (
        <p className="callout info">
          Empty in the Lumen email, so DIA filled {mail.system_fields.map(fieldLabel).join(", ")} from the ServiceNow order form
          (marked “Filled by system”). Nothing to type: check the preview and approve.
        </p>
      )}
      {pending && Object.keys(mail.ai_disagree || {}).length > 0 && (
        <div className="callout warn">
          <SparkIcon size={14} /> The AI scan read a different value than the label rules. DIA kept the rules' value; use Edit if the AI is right:
          <ul>
            {Object.entries(mail.ai_disagree).map(([name, value]) => (
              <li key={name}>
                {fieldLabel(name)}: AI read “{value}”
              </li>
            ))}
          </ul>
        </div>
      )}
      {mail.ai_check && (mail.parsed?.ai_fields || []).length > 0 && (
        <p className="callout info">
          <SparkIcon size={14} /> The AI scan found {(mail.parsed?.ai_fields || []).map(fieldLabel).join(", ")} under labels DIA did not
          recognise (marked “Found by AI”). Compare them with the Lumen email below before approving, or use Edit to correct one.
        </p>
      )}
      {mail.status === "FAILED" && !mail.can_retry && (
        <p className="callout bad">
          {mail.failure_detail} This step may have partly completed, so DIA does not retry it automatically. Check ServiceNow and
          SharePoint, then close it with a note.
        </p>
      )}

      {mail.parsed && <TemplateData mail={mail} refresh={refresh} />}
      {mail.checks?.some((c) => c.result !== "MATCH") && <Comparison checks={mail.checks} />}

      <section className="grid-2" aria-label="Both emails">
        <article className="card table-card">
          <div className="email-head">
            <h2 className="section-title">Incoming · Lumen Email</h2>
            <p className="muted small">From: {mail.sender}<br />Subject: {mail.subject}<br />Received: {formatDateTime(mail.received_at)}</p>
          </div>
          <EmailFrame html={mail.received_html} text={mail.received_text} title="Lumen email" />
        </article>
        <article className="card table-card">
          <div className="email-head">
            <h2 className="section-title">{mail.status === "SENT" ? "Sent · Brightspeed Email" : "Outgoing · Brightspeed Email (Preview)"}</h2>
            {draft ? (
              <p className="muted small">
                From: {draft.from} · To: {draft.to.join(", ") || "— (no customer email in ServiceNow)"}<br />
                BCC: {draft.bcc.join(", ") || "—"}<br />Subject: {draft.subject}
              </p>
            ) : (
              <p className="muted small">No Brightspeed email for this mail yet.</p>
            )}
          </div>
          {draft ? (
            <EmailFrame html={draft.html} title="Brightspeed email" />
          ) : (
            <div className="empty-state">
              <p className="empty-title">{mail.needs_fix ? "The preview appears once the missing values are filled in" : "Nothing to preview"}</p>
              <p className="muted">{mail.needs_fix ? "Save the values above to rebuild the email." : describeMail(mail).reason}</p>
            </div>
          )}
        </article>
      </section>

      {pending && (
        <section className="card pad-lg stack" aria-label="What approve does">
          <h2 className="section-title">Approve &amp; Send Will</h2>
          <Stepper steps={["Send the Brightspeed email", "Write order notes to ServiceNow", "Tick the sent flag in SharePoint", "Log who approved and when"]} />
        </section>
      )}

      <ServiceNowPanel mail={mail} />

      <div className="grid-2">
        <SentEmails emails={mail.sent_emails} messageId={mail.message_id} orderNumber={mail.parsed?.order_number} />
        <History mail={mail} />
      </div>

      {modal === "approve" && (
        <ConfirmModal
          title={`Send ${TEMPLATE_LABELS[mail.category] || ""} Email?`}
          message="This can’t be undone. DIA checks “already sent” once more before sending."
          details={[
            ["Order", mail.order_number],
            ["To", draft?.to.join(", ")],
            ["BCC", draft?.bcc.join(", ") || "—"],
            ["Then", "ServiceNow notes, SharePoint flag"],
          ]}
          confirmLabel="Approve & Send"
          busy={busy}
          onConfirm={approve}
          onCancel={() => setModal(null)}
        />
      )}
      {modal === "reject" && (
        <ConfirmModal
          title="Reject This Email?"
          message="Nothing is sent and ServiceNow and SharePoint are not updated. The mail stays in the history as Rejected."
          confirmLabel="Reject"
          danger
          busy={busy}
          onConfirm={() => act(() => api.reject(mail.message_id), "Rejected")}
          onCancel={() => setModal(null)}
        />
      )}
      {modal === "retry" && <RetryModal mail={mail} busy={busy} act={act} close={() => setModal(null)} />}
      {modal === "close" && <CloseModal mail={mail} busy={busy} act={act} close={() => setModal(null)} />}
    </>
  );
}

function TemplateData({ mail, refresh }) {
  const { showToast } = useToast();
  const parsed = mail.parsed;
  const needsFix = mail.needs_fix;
  const toFix = new Set([...(parsed.missing || []), ...(parsed.invalid || [])]);
  const aiFields = new Set(parsed.ai_fields || []);
  const aiDisagree = parsed.ai_disagree || {};
  const systemFields = new Set(parsed.system_fields || []);
  const [values, setValues] = useState({});
  const [errors, setErrors] = useState({});
  const [editing, setEditing] = useState(new Set()); // AI values the reviewer chose to correct
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    setValues({});
    setErrors({});
    setEditing(new Set());
  }, [mail.message_id, parsed]);

  const names = ["order_number", ...Object.keys(parsed.fields || {}).filter((n) => !LONG_FIELDS.has(n)), ...(parsed.missing || []).filter((n) => n !== "order_number")];
  const unique = [...new Set(names)];
  const valueOf = (name) => (name === "order_number" ? parsed.order_number : parsed.fields?.[name]) || "";
  const hasInput = (name) => (needsFix && toFix.has(name)) || editing.has(name);
  const open = unique.filter(hasInput);
  const canEditAi = mail.status === "PENDING" && (mail.ai_check || needsFix);
  const filled = unique.filter((n) => !toFix.has(n)).length;

  async function save() {
    const next = {};
    for (const name of open) if (!(values[name] || "").trim()) next[name] = "Enter a value";
    setErrors(next);
    if (Object.keys(next).length) return;
    setSaving(true);
    try {
      const result = await api.saveFields(mail.message_id, Object.fromEntries(open.map((n) => [n, values[n].trim()])));
      showToast(result.can_approve ? "Saved · the Brightspeed email is ready to approve" : "Saved · some values still need a fix", result.can_approve ? "success" : "error");
      await refresh();
    } catch (error) {
      showToast(error.message, "error");
    } finally {
      setSaving(false);
    }
  }

  function startEdit(name) {
    setEditing(new Set([...editing, name]));
    setValues({ ...values, [name]: valueOf(name) });
  }

  function cancelEdit(name) {
    const next = new Set(editing);
    next.delete(name);
    setEditing(next);
    setErrors({ ...errors, [name]: "" });
  }

  function check(name) {
    if (parsed.missing?.includes(name)) return <StatusBadge tone="pend">Missing</StatusBadge>;
    if (parsed.invalid?.includes(name)) return <StatusBadge tone="pend">Not Valid</StatusBadge>;
    if (aiFields.has(name)) return <StatusBadge tone="info"><SparkIcon size={12} /> Found by AI · Check</StatusBadge>;
    if (name in aiDisagree) return <StatusBadge tone="pend"><SparkIcon size={12} /> AI read “{aiDisagree[name]}”</StatusBadge>;
    if (parsed.sources?.[name] === "Entered by reviewer") return <StatusBadge tone="info">Entered by Reviewer</StatusBadge>;
    if (systemFields.has(name)) return <StatusBadge tone="info">Filled by System </StatusBadge>;
    return <StatusBadge tone="sent">Filled</StatusBadge>;
  }

  function source(name) {
    const label = parsed.sources?.[name];
    if (!label) return "Not in the Email";
    if (label === "Entered by reviewer") return "—";
    if (systemFields.has(name)) return "Empty in the Email · ServiceNow Order Form";
    if (aiFields.has(name)) return label === "(label not given)" ? "AI · Label Not Given" : `“${label}” · AI`;
    return `“${label}”`;
  }

  return (
    <section className="card table-card" aria-label="Template data">
      <div className="table-toolbar">
        <h2 className="section-title">Template Data · From the Lumen Email</h2>
        <span className="muted">
          {filled} of {unique.length} filled{toFix.size ? ` · ${toFix.size} to fix` : ""}{aiFields.size ? ` · ${aiFields.size} found by AI` : ""}
        </span>
      </div>
      <div className="table-scroll">
        <table className="data-table" style={{ minWidth: 760 }}>
          <thead><tr><th>Template Field</th><th>Value</th><th>Found Under Lumen Label</th><th>Check</th></tr></thead>
          <tbody>
            {unique.map((name) => {
              const input = hasInput(name);
              const isFix = needsFix && toFix.has(name);
              return (
                <tr key={name} className={isFix ? "row-pend" : aiFields.has(name) ? "row-ai" : ""}>
                  <td className={input ? "strong" : ""}>{fieldLabel(name)}</td>
                  <td>
                    {input ? (
                      <label className="field fix-field">
                        <span>
                          {isFix
                            ? valueOf(name) ? `Email had “${valueOf(name)}” · enter the correct value` : "Enter value to continue"
                            : "Correct the value the AI found"}
                        </span>
                        <span className="input-row">
                          <input
                            value={values[name] || ""}
                            onChange={(e) => {
                              setValues({ ...values, [name]: e.target.value });
                              setErrors({ ...errors, [name]: "" });
                            }}
                            aria-label={fieldLabel(name)}
                            aria-invalid={Boolean(errors[name])}
                            aria-describedby={errors[name] ? `err-${name}` : undefined}
                          />
                          {editing.has(name) && <button className="btn sm" onClick={() => cancelEdit(name)}>Cancel</button>}
                        </span>
                        {errors[name] && <span id={`err-${name}`} className="field-error">{errors[name]}</span>}
                      </label>
                    ) : (
                      <span className="value-row">
                        <span className="num">{valueOf(name) || <span className="muted">—</span>}</span>
                        {(aiFields.has(name) || name in aiDisagree) && canEditAi && (
                          <button className="btn sm" onClick={() => startEdit(name)} aria-label={`Edit ${fieldLabel(name)}`}>
                            <EditIcon size={13} />Edit
                          </button>
                        )}
                      </span>
                    )}
                  </td>
                  <td className="muted">{source(name)}</td>
                  <td>{check(name)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <div className="table-footer between">
        <span className="muted">From ServiceNow (not from the email): customer email (To) and sales contact (BCC).</span>
        {open.length > 0 && (
          <button className="btn primary" onClick={save} disabled={saving}><EditIcon size={15} />{saving ? "Saving…" : "Save and Rebuild Email"}</button>
        )}
      </div>
    </section>
  );
}

function Comparison({ checks }) {
  return (
    <section className="card table-card" aria-label="Email compared with ServiceNow">
      <div className="table-toolbar">
        <h2 className="section-title">Email Compared with ServiceNow</h2>
        <span className="muted">Fix the order form in ServiceNow if it is wrong, then retry</span>
      </div>
      <div className="table-scroll">
        <table className="data-table">
          <thead><tr><th>Field</th><th>In the Email</th><th>In ServiceNow</th><th>Result</th></tr></thead>
          <tbody>
            {checks.map((c) => (
              <tr key={c.field} className={c.result === "MATCH" ? "" : "row-mis"}>
                <td>{c.label}</td>
                <td className="num">{c.mail_value || <span className="muted">—</span>}</td>
                <td className="num">{c.servicenow_value || <span className="muted">empty</span>}</td>
                <td><StatusBadge tone={c.result === "MATCH" ? "sent" : c.result === "MISSING" ? "info" : "mis"}>{c.result === "MATCH" ? "Match" : c.result === "MISSING" ? "Empty in ServiceNow · Lumen Value Used" : "Differs"}</StatusBadge></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- fallout

function FalloutView({ mail, refresh }) {
  const { showToast } = useToast();
  const [modal, setModal] = useState(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [noteError, setNoteError] = useState("");

  async function act(fn, success) {
    setBusy(true);
    try {
      const message = await fn();
      showToast(message || success, message?.startsWith?.("Still") ? "error" : "success");
      setModal(null);
      await refresh();
    } catch (error) {
      showToast(error.message, "error");
    } finally {
      setBusy(false);
    }
  }

  async function saveNote() {
    if (!note.trim()) return setNoteError("Write a note first");
    setNoteError("");
    await act(async () => {
      await api.addNote(mail.message_id, note);
      setNote("");
      return "Note saved";
    });
  }

  const actions = (
    <>
      <button className="btn" onClick={() => setModal("preview")}><MailIcon size={15} />Preview Lumen Email</button>
      {mail.can_close && <button className="btn" onClick={() => setModal("close")}>Close as Handled Manually</button>}
      <button className="btn primary" onClick={() => setModal("retry")} disabled={!mail.can_retry}><RefreshIcon size={15} />Retry Workflow</button>
    </>
  );

  return (
    <>
      <Header mail={mail} actions={actions} />
      <p className="callout bad">
        No DIA order form in ServiceNow has Lumen order id <strong>{mail.order_number}</strong>. The support team has been alerted. Nothing
        was sent to the customer and ServiceNow and SharePoint were not changed, so retrying is safe.
      </p>
      <div className="grid-2 align-start">
        <div className="stack">
          <History mail={mail} title="What Happened" />
          <section className="card pad-lg stack" aria-label="How to resolve">
            <h2 className="section-title">How to Resolve</h2>
            <ol className="plain-steps">
              <li>
                Look for order{" "}
                {/* Placeholder: will open the DIA orders page for this order. Does nothing for now. */}
                <a href="#" onClick={(e) => e.preventDefault()} title="Open in DIA orders (link not connected yet)">
                  <strong>{mail.order_number}</strong>
                </a>{" "}
                in the DIA order form in ServiceNow.
              </li>
              <li>If it is there under a different number (for example a typo), ask IT Support to correct the Lumen order id.</li>
              <li>If it does not exist, the order form entry needs to be created first.</li>
              <li>Retry the workflow. If the order is found, the email waits for your approval.</li>
            </ol>
            <label className="field">
              <span>Resolution Note (Saved with This Entry)</span>
              <textarea rows={3} value={note} onChange={(e) => { setNote(e.target.value); setNoteError(""); }} aria-invalid={Boolean(noteError)} aria-describedby={noteError ? "note-error" : undefined} placeholder="e.g. Order id was typed as 5513035; corrected by IT Support" />
              {noteError && <span id="note-error" className="field-error">{noteError}</span>}
            </label>
            <div><button className="btn" onClick={saveNote} disabled={busy}><NoteIcon size={15} />Save Note</button></div>
          </section>
        </div>
        <div className="stack">
          <section className="card pad-lg stack" aria-label="Retry steps">
            <h2 className="section-title">Retry Runs the Full Workflow Again</h2>
            <p className="muted">Same steps as a new email. It stops for your approval before anything reaches the customer, and the support team is not alerted a second time.</p>
            {[
              ["Find the order in ServiceNow", "Automatic"],
              ["Find or create the SharePoint row; check “already sent”", "Automatic"],
              ["Read the Lumen email and build the Brightspeed email", "Automatic"],
              ["Preview both emails and approve", "Waits for You", true],
              ["Send the customer email", "After Approval"],
              ["Update ServiceNow order notes", "After Send"],
              ["Tick the sent flag in SharePoint", "After Send"],
            ].map(([text, when, waits], i) => (
              <div key={text} className={`list-item ${waits ? "waits" : ""}`}>
                <span className={waits ? "strong" : ""}>{i + 1} · {text}</span>
                <StatusBadge tone={waits ? "pend" : "skip"}>{when}</StatusBadge>
              </div>
            ))}
          </section>
          <SentEmails emails={mail.sent_emails} messageId={mail.message_id} orderNumber={mail.parsed?.order_number} />
        </div>
      </div>

      {modal === "preview" && (
        <div className="modal-overlay" onClick={() => setModal(null)}>
          <div className="modal wide" role="dialog" aria-modal="true" aria-label="Lumen email" onClick={(e) => e.stopPropagation()}>
            <div className="modal-top"><h3>Lumen Email · {mail.subject}</h3><button className="btn sm" onClick={() => setModal(null)} aria-label="Close"><XIcon size={14} /></button></div>
            <EmailFrame html={mail.received_html} text={mail.received_text} title="Lumen email" height={560} />
          </div>
        </div>
      )}
      {modal === "retry" && <RetryModal mail={mail} busy={busy} act={act} close={() => setModal(null)} />}
      {modal === "close" && <CloseModal mail={mail} busy={busy} act={act} close={() => setModal(null)} />}
    </>
  );
}

// ---------------------------------------------------------------- shared pieces

function RetryModal({ mail, busy, act, close }) {
  return (
    <ConfirmModal
      title="Retry the Workflow?"
      message="DIA looks the order up again and rebuilds the email. Nothing is sent to the customer until you approve it."
      confirmLabel="Retry"
      busy={busy}
      onConfirm={() =>
        act(async () => {
          const result = await api.retry(mail.message_id);
          if (result.status === "PENDING") return result.can_approve ? "Order found · the Brightspeed email is ready for review" : "Order found · some values need a fix";
          if (result.failure_reason === "ORDER_NOT_FOUND") return `Still not found in ServiceNow: ${mail.order_number}`;
          return `Retry finished: ${describeMail(result).label} · ${describeMail(result).reason}`;
        })
      }
      onCancel={close}
    />
  );
}

function CloseModal({ mail, busy, act, close }) {
  return (
    <ConfirmModal
      title="Close as Handled Manually?"
      message="Use this when the email was dealt with outside DIA. Nothing is sent and no system is updated."
      noteLabel="How was it handled? (required)"
      confirmLabel="Close"
      busy={busy}
      onConfirm={(text) => act(() => api.close(mail.message_id, text), "Closed")}
      onCancel={close}
    />
  );
}

/** The order as it is in ServiceNow right now (read live), next to the last note DIA wrote to it. */
function ServiceNowPanel({ mail }) {
  const snow = useAsync(() => api.servicenow(mail.message_id), [mail.message_id, mail.servicenow_updated_at, mail.status]);
  const d = snow.data;
  const live = d?.mode === "live";
  let verdict = null;
  if (d?.found && d.dia_update) {
    const later = d.replaced_by;
    verdict = d.note_matches
      ? <p className="callout good"><CheckIcon size={14} /> ServiceNow has the note DIA wrote on {formatDateTime(d.dia_update.at)}.</p>
      : later
      ? <p className="callout info">
          DIA wrote "{d.dia_update.note}" on {formatDateTime(d.dia_update.at)}. A later{" "}
          <a href={`#/mail/${encodeURIComponent(later.message_id)}`}>{TEMPLATE_LABELS[later.category] || "email"} email</a> for this order
          has since replaced the order notes ({formatDateTime(later.at)}). This is expected: ServiceNow keeps only the latest note.
        </p>
      : <p className="callout warn">DIA wrote a note on {formatDateTime(d.dia_update.at)}, but the order notes in ServiceNow are different now (changed since, or the update did not stick).</p>;
  } else if (d?.found) {
    verdict = <p className="callout info">DIA has not updated this order yet. The order notes are written when the Brightspeed email is sent.</p>;
  }
  return (
    <section className="card table-card" aria-label="ServiceNow order">
      <div className="table-toolbar">
        <h2 className="section-title">ServiceNow Order{d?.order_number ? ` · ${d.order_number}` : ""}{d && !live ? " · Mock Store" : ""}</h2>
        <span className="header-actions">
          {d?.link && <a className="btn sm" href={d.link} target="_blank" rel="noreferrer">Open in ServiceNow</a>}
          <button className="btn sm" onClick={snow.reload} disabled={snow.loading}><RefreshIcon size={13} />{snow.loading ? "Reading…" : "Refresh"}</button>
        </span>
      </div>
      <div className="pad stack">
        <ErrorBanner error={snow.error} onRetry={snow.reload} />
        {snow.loading && !d && <SkeletonBlock lines={3} />}
        {d && !d.order_number && <p className="muted">No order number was read from this email, so there is no ServiceNow order to show.</p>}
        {d && d.order_number && !d.found && <p className="muted">Order {d.order_number} is not in ServiceNow.</p>}
        {verdict}
        {d?.found && (
          <table className="data-table">
            <tbody>
              {d.fields.map((f) => (
                <tr key={f.name}>
                  <td className="nowrap strong" style={{ width: 200 }}>{f.label}</td>
                  <td>{f.value || <span className="muted">empty</span>}</td>
                </tr>
              ))}
              {(d.updated_on || d.updated_by) && (
                <tr>
                  <td className="nowrap strong">Last Updated</td>
                  <td>{d.updated_on || "—"}{d.updated_by ? ` by ${d.updated_by}` : ""} <span className="muted small">(ServiceNow time)</span></td>
                </tr>
              )}
            </tbody>
          </table>
        )}
      </div>
    </section>
  );
}

function SentEmails({ emails, messageId, orderNumber }) {
  const [open, setOpen] = useState(null);
  const [state, setState] = useState({ loading: false, email: null, error: null });

  async function inspect(id) {
    setOpen(id);
    setState({ loading: true, email: null, error: null });
    try {
      setState({ loading: false, email: await api.sentEmail(id), error: null });
    } catch (error) {
      setState({ loading: false, email: null, error });
    }
  }

  return (
    <section className="card table-card" aria-label="Emails sent for this order">
      <h2 className="section-title pad-title">Emails Sent for {orderNumber ? `Order ${orderNumber}` : "This Entry"}</h2>
      {!emails?.length ? (
        <p className="muted pad">No emails sent yet.</p>
      ) : (
        <table className="data-table">
          <thead><tr><th>Time</th><th>Email</th><th>To</th><th>From</th><th /></tr></thead>
          <tbody>
            {emails.map((e) => (
              <tr key={e.id}>
                <td className="nowrap">{formatDateTime(e.at)}</td>
                <td>{e.route === "SALESFORCE_FALLOUT" ? "Fallout Alert" : `${TEMPLATE_LABELS[e.route] || e.route} to Customer`}</td>
                <td className="reason" title={e.to_addrs}>{e.to_addrs}</td>
                <td className="nowrap">
                  {!e.message_id || e.message_id === messageId
                    ? <span className="muted">This Email</span>
                    : <a href={`#/mail/${encodeURIComponent(e.message_id)}`}>Other Lumen Email</a>}
                </td>
                <td className="right"><button className="btn sm" onClick={() => inspect(e.id)}>Inspect</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {open && (
        <div className="modal-overlay" onClick={() => setOpen(null)}>
          <div className="modal wide" role="dialog" aria-modal="true" aria-label="Sent Email" onClick={(ev) => ev.stopPropagation()}>
            <div className="modal-top">
              <h3>{state.email?.subject || "Sent Email"}</h3>
              <button className="btn sm" onClick={() => setOpen(null)} aria-label="Close"><XIcon size={14} /></button>
            </div>
            {state.loading && <SkeletonBlock lines={6} />}
            <ErrorBanner error={state.error} />
            {state.email && (
              <>
                <p className="muted small">Sent {formatDateTime(state.email.at)} · To: {state.email.to_addrs}{state.email.bcc_addrs ? ` · BCC: ${state.email.bcc_addrs}` : ""}</p>
                <EmailFrame html={state.email.html} title="Sent Email" height={560} />
              </>
            )}
          </div>
        </div>
      )}
    </section>
  );
}

const EVENT_ICON = {
  FALLOUT: [SearchMinusIcon, "#DC3545"],
  PROBLEM: [AlertIcon, "#DC3545"],
  NEEDS_REVIEW: [AlertIcon, "#B45309"],
  EMAIL_SENT: [SendIcon, "#595959"],
  COMPLETED: [CheckIcon, "#198754"],
  APPROVED: [CheckIcon, "#198754"],
  FIELDS_EDITED: [EditIcon, "#8A6500"],
  AI_SCAN: [SparkIcon, "#6D28D9"],
  AI_AUTO_SENT: [SparkIcon, "#198754"],
  SERVICENOW_UPDATED: [DatabaseIcon, "#198754"],
  NOTE: [NoteIcon, "#8A6500"],
  RETRY: [RefreshIcon, "#8A6500"],
  REJECTED: [XIcon, "#DC3545"],
  CLOSED: [CheckIcon, "#595959"],
};

function History({ mail, title = "History" }) {
  const events = [{ id: "received", at: mail.received_at, kind: "RECEIVED", detail: `${mail.subject}` }, ...(mail.events || [])];
  return (
    <section className="card pad-lg" aria-label={title}>
      <h2 className="section-title" style={{ marginBottom: 8 }}>{title}</h2>
      <ol className="activity-list">
        {events.map((e) => {
          const [Icon, color] = EVENT_ICON[e.kind] || [MailIcon, "#595959"];
          const label = e.kind === "RECEIVED" ? "Lumen Email Received" : EVENT_LABELS[e.kind] || e.kind;
          // These kinds carry a default detail that only repeats the label.
          const detail = ["READY_FOR_APPROVAL", "COMPLETED"].includes(e.kind) ? "" : humanize(e.detail);
          return (
            <li key={e.id} className="activity-row">
              <Icon size={16} color={color} strokeWidth={1.9} />
              <span className="grow">
                {label}
                {detail && <span className="muted"> · {detail}</span>}
              </span>
              <span className="muted small nowrap">{formatDateTime(e.at)}</span>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
