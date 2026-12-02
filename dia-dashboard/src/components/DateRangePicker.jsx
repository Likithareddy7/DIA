import { useState } from "react";
import { formatDay, MAX_RANGE_DAYS, presetRange, RANGE_PRESETS, rangeDays } from "../lib/format.js";

/** Preset selector (default: last 30 days) with optional custom from/to dates (at most MAX_RANGE_DAYS days). */
export function DateRangePicker({ range, onChange }) {
  const [draft, setDraft] = useState({ start: range.start, end: range.end });
  const [error, setError] = useState("");

  function pick(id) {
    if (id === "custom") {
      setDraft({ start: range.start, end: range.end });
      onChange({ ...range, preset: "custom" });
    } else {
      setError("");
      onChange(presetRange(id));
    }
  }

  function applyCustom() {
    if (!draft.start || !draft.end) return setError("Choose both dates");
    if (draft.start > draft.end) return setError("The start date must be on or before the end date");
    const days = rangeDays(draft.start, draft.end);
    if (days > MAX_RANGE_DAYS) return setError(`Choose at most ${MAX_RANGE_DAYS} days (this range is ${days} days)`);
    setError("");
    onChange({ preset: "custom", start: draft.start, end: draft.end });
  }

  return (
    <div className="range-picker">
      <label className="field">
        <span>Date range</span>
        <select value={range.preset} onChange={(e) => pick(e.target.value)} style={{ minWidth: 170 }}>
          {RANGE_PRESETS.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
        </select>
      </label>
      {range.preset === "custom" ? (
        <>
          <label className="field">
            <span>From</span>
            <input type="date" value={draft.start} max={draft.end || undefined} onChange={(e) => setDraft({ ...draft, start: e.target.value })} />
          </label>
          <label className="field">
            <span>To</span>
            <input type="date" value={draft.end} min={draft.start || undefined} onChange={(e) => setDraft({ ...draft, end: e.target.value })} />
          </label>
          <button className="btn" onClick={applyCustom}>Apply</button>
          {error ? <span className="field-error" role="alert">{error}</span> : <span className="muted small">Up to {MAX_RANGE_DAYS} days</span>}
        </>
      ) : (
        <span className="muted range-label">
          {range.start === range.end ? formatDay(range.start) : `${formatDay(range.start)} – ${formatDay(range.end)}`}
        </span>
      )}
    </div>
  );
}
