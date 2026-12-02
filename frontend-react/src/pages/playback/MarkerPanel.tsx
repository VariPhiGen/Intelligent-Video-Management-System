import { fmtWall } from './coverage';
import './markers.css';
import { PRESENCE_META, type MarksStatus, type PresenceKind, type TimelineMark } from './timelineMarks';

export function marksInView(marks: TimelineMark[], view: { start: number; end: number }) {
  return marks.filter(m => m.start * 1000 <= view.end && (m.end ?? m.start) * 1000 >= view.start);
}

export function MarkerPanel({ marks, kinds, hidden, status, truncated, selected, onToggle, onReset,
  onSelect, onZoom, onDismiss, onRetry }: {
  marks: TimelineMark[];
  kinds: PresenceKind[];
  hidden: ReadonlySet<string>;
  status: MarksStatus;
  truncated: boolean;
  selected: TimelineMark | null;
  onToggle: (key: string) => void;
  onReset: () => void;
  onSelect: (mark: TimelineMark) => void;
  onZoom: (mark: TimelineMark) => void;
  onDismiss: () => void;
  onRetry: () => void;
}) {
  const legend = new Map<string, { label: string; color: string; count: number }>(
    kinds.map(k => [PRESENCE_META[k].key, { ...PRESENCE_META[k], count: 0 }]));
  for (const m of marks) {
    const entry = legend.get(m.activity);
    if (entry) entry.count++;
    else legend.set(m.activity, { label: m.label, color: m.color, count: 1 });
  }
  const visible = marks.filter(m => !hidden.has(m.activity));
  const allHidden = legend.size > 0 && [...legend.keys()].every(key => hidden.has(key));
  return <section className="pb-marker-panel" aria-label="Timeline activity">
    <div className="pb-marker-heading">
      <strong>Timeline activity</strong>
      <span className="hint">In the visible time range · counts are activity periods, not unique objects</span>
      {hidden.size > 0 && <button className="btn-ghost btn-sm" onClick={onReset}>Show all / Reset filters</button>}
    </div>
    <div className="pb-marker-filters" role="group" aria-label="Activity filters">
      {[...legend].map(([key, entry]) => <label key={key} className="pb-activity-filter" data-active={!hidden.has(key)}>
        <input type="checkbox" checked={!hidden.has(key)} onChange={() => onToggle(key)} />
        <span className="pb-mark-dot" style={{ background: entry.color }} />
        {entry.label} <span className="hint">{entry.count}</span>
      </label>)}
    </div>
    <div role="status" className="hint">
      {status === 'loading' ? 'Loading activity…'
        : status === 'unavailable' ? 'Activity is unavailable for this camera.'
        : status === 'error' ? <>Could not refresh activity. Previously loaded results may be shown. <button className="btn-ghost btn-sm" onClick={onRetry}>Retry</button></>
        : allHidden ? 'All activity types are hidden. Reset filters to show them.'
        : !visible.length ? 'No activity in this period with the selected filters.' : null}
      {truncated && <span> Results are limited. Zoom in to see more detail.</span>}
    </div>
    {selected && <div className="pb-selected-marker" aria-label="Selected activity">
      <div>
        <strong><span className="pb-mark-dot" style={{ background: selected.color, display: 'inline-block', marginRight: 8 }} />{selected.label}</strong>
        <div className="hint">{fmtWall(selected.start)}{selected.end != null && ` – ${fmtWall(selected.end)}`}</div>
        <div className="hint">
          {selected.end != null ? `Duration: ${Math.max(0, Math.round(selected.end - selected.start))} seconds` : 'Point event or ongoing activity'}
          {selected.zone && ` · Zone: ${selected.zone}`}
          {selected.objectClass && ` · ${selected.objectClass}`}
          {selected.confidence != null && ` · Confidence: ${Math.round(selected.confidence * 100)}%`}
        </div>
      </div>
      <div className="pb-marker-actions">
        <button className="btn-primary btn-sm" onClick={() => onSelect(selected)}>Play from here</button>
        <button className="btn-ghost btn-sm" onClick={() => onZoom(selected)}>Zoom to activity</button>
        <button className="btn-ghost btn-sm" onClick={onDismiss} aria-label="Dismiss selected activity">×</button>
      </div>
    </div>}
    {visible.length > 0 && <details className="pb-activity-list">
      <summary>Browse activity ({visible.length})</summary>
      <div className="pb-activity-items" role="group" aria-label="Activity in this time range">
        {visible.map((m, i) => <button key={`${m.id}:${m.start}:${i}`} className="pb-activity-item"
          aria-pressed={selected?.id === m.id} onClick={() => onSelect(m)}>
          <span className="pb-mark-dot" style={{ background: m.color }} />
          <span>{m.label}</span><time>{fmtWall(m.start)}</time>{m.zone && <span>{m.zone}</span>}
        </button>)}
      </div>
    </details>}
  </section>;
}
