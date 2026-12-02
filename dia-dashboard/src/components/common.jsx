// Small shared components, ported from the other app (StatusBadge, EmptyState, Skeleton, Stepper, ConfirmModal).

import { useEffect, useState } from "react";

export function StatusBadge({ tone, children }) {
  return <span className={`badge ${tone || "skip"}`}>{children}</span>;
}

export function EmptyState({ title, description, action }) {
  return (
    <div className="empty-state">
      <p className="empty-title">{title}</p>
      {description && <p className="muted">{description}</p>}
      {action && <div style={{ marginTop: 12 }}>{action}</div>}
    </div>
  );
}

export function Skeleton({ height = 16, width = "100%" }) {
  return <div className="skeleton" style={{ height, width, marginBottom: 8 }} />;
}

export function SkeletonBlock({ lines = 3 }) {
  return (
    <div aria-busy="true" aria-label="Loading">
      {Array.from({ length: lines }).map((_, i) => (
        <Skeleton key={i} width={i === lines - 1 ? "60%" : "100%"} />
      ))}
    </div>
  );
}

export function Stepper({ steps }) {
  return (
    <ol className="stepper">
      {steps.map((label, i) => (
        <li key={label} className="stepper-step">
          {i + 1}. {label}
        </li>
      ))}
    </ol>
  );
}

export function MetricCard({ label, value, tone, sub }) {
  return (
    <div className="metric-card">
      <div className="muted">{label}</div>
      <div className={`metric-value ${tone || ""}`}>{value}</div>
      {sub && <div className="metric-sub">{sub}</div>}
    </div>
  );
}

export function ErrorBanner({ error, onRetry }) {
  if (!error) return null;
  return (
    <div className="banner error" role="alert">
      <span>{String(error.message || error)}</span>
      {onRetry && <button className="btn sm" onClick={onRetry}>Try again</button>}
    </div>
  );
}

/**
 * Confirmation dialog. Optional `noteLabel` asks for text (required) before confirming;
 * the text is passed to onConfirm. Escape or Cancel closes it.
 */
export function ConfirmModal({ title, message, details, confirmLabel = "Confirm", danger = false, noteLabel, busy, onConfirm, onCancel }) {
  const [note, setNote] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    const onKey = (e) => e.key === "Escape" && !busy && onCancel();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [busy, onCancel]);

  function submit() {
    if (noteLabel && !note.trim()) {
      setError("Add a note before continuing");
      return;
    }
    onConfirm(note.trim());
  }

  return (
    <div className="modal-overlay" onClick={() => !busy && onCancel()}>
      <div className="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title" onClick={(e) => e.stopPropagation()}>
        <h3 id="modal-title">{title}</h3>
        {message && <p className="muted modal-message">{message}</p>}
        {details && (
          <dl className="modal-details">
            {details.map(([label, value]) => (
              <div key={label} className="modal-detail-row">
                <dt className="muted">{label}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
        )}
        {noteLabel && (
          <label className="field">
            <span>{noteLabel}</span>
            <textarea
              rows={3}
              value={note}
              autoFocus
              aria-invalid={Boolean(error)}
              aria-describedby={error ? "modal-note-error" : undefined}
              onChange={(e) => {
                setNote(e.target.value);
                setError("");
              }}
            />
            {error && <span id="modal-note-error" className="field-error">{error}</span>}
          </label>
        )}
        <div className="modal-actions">
          <button className="btn" onClick={onCancel} disabled={busy}>Cancel</button>
          <button className={`btn ${danger ? "danger" : "primary"}`} onClick={submit} disabled={busy} autoFocus={!noteLabel}>
            {busy ? "Working…" : confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

/** Shows an email's HTML without running any script in it (sandboxed, no same-origin). */
export function EmailFrame({ html, text, title, height = 520 }) {
  if (!html && !text) return <p className="muted">No content.</p>;
  if (!html) return <pre className="email-text">{text}</pre>;
  return <iframe className="email-frame" title={title} sandbox="" srcDoc={html} style={{ height }} />;
}
