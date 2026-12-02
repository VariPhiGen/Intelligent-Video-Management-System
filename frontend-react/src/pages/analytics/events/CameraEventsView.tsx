/**
 * A chronological event log, across all cameras or scoped to one camera.
 * Camera, activity and date filters are applied by the API to retained events.
 *
 * While the range is open-ended (no "To"), the newest page is re-read on a poll
 * and merged over what is already loaded, so new events appear at the top
 * without throwing away the older pages the operator scrolled to.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ApiError } from '@/lib/api';
import {
  fetchEvents, isEntryExit, localInputToIso, type AiEvent, type CameraEventsCard, type EventQuery,
} from '@/lib/aiEvents';
import { ActivityChip, CrossingLabel } from './LiveEventTicker';
import { fmtEventDuration, fmtEventTime, mergePages } from './eventsModel';
import { EventSummary } from './EventSummary';
import { HeatmapDateTimeField } from '../heatmap/HeatmapDateTimeField';

/** `YYYY-MM-DDTHH:mm` in local time, the value the From / To fields hold. */
function toLocalInput(d: Date): string {
  const p = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}

/** One-click ranges; each sets "From" and leaves "To" open so new events keep arriving. */
const QUICK_RANGES: { label: string; from: () => Date }[] = [
  { label: 'Last hour', from: () => new Date(Date.now() - 3600_000) },
  { label: 'Last 24 hours', from: () => new Date(Date.now() - 24 * 3600_000) },
  { label: 'Today', from: () => { const d = new Date(); d.setHours(0, 0, 0, 0); return d; } },
  { label: 'Last 7 days', from: () => new Date(Date.now() - 7 * 24 * 3600_000) },
];

export const PAGE_SIZE = 50;
export const VIEW_POLL_MS = 10_000;

export function CameraEventsView({ card, cards = [], canPlayback, onOpenPlayback, onBack }: {
  card?: CameraEventsCard;
  cards?: CameraEventsCard[];
  canPlayback: boolean;
  onOpenPlayback: (ev: AiEvent) => void;
  onBack?: () => void;
}) {
  const camera = card?.camera;
  const [cameraFilter, setCameraFilter] = useState('');
  // Keep historical camera/activity choices after changing filters, even if
  // those activities are no longer in the current configuration.
  const [observed, setObserved] = useState<AiEvent[]>([]);
  const remember = useCallback((page: AiEvent[]) => setObserved(prev =>
    [...new Map([...prev, ...page].map(e => [`${e.camera.slug}:${e.activity.key}`, e])).values()]), []);
  const activities = useMemo(() => {
    const entries = [...new Map([...(card?.activities ?? cards.flatMap(c => c.activities)), ...observed.map(e => e.activity)]
      .map(a => [a.key, a])).values()];
    return card ? entries : entries.sort((a, b) => a.label.localeCompare(b.label));
  }, [card, cards, observed]);
  const cameraOptions = useMemo(() => [...new Map([...cards.map(c => c.camera), ...observed.map(e => e.camera)]
    .map(c => [c.slug, c])).values()].sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true })), [cards, observed]);
  const [paused, setPaused] = useState(false);
  const [showSummary, setShowSummary] = useState(true);
  const [summaryRevision, setSummaryRevision] = useState(0);
  const pausedRef = useRef(paused); pausedRef.current = paused;
  const [refreshing, setRefreshing] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const [activity, setActivity] = useState('');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const [events, setEvents] = useState<AiEvent[] | null>(null);
  const eventsRef = useRef(events); eventsRef.current = events;
  const [nextBefore, setNextBefore] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const fromIso = localInputToIso(from);
  const toIso = localInputToIso(to);
  const nowIso = new Date().toISOString();
  const rangeError = fromIso && fromIso > nowIso ? '"From" is in the future — pick a time that has already passed.'
    : fromIso && toIso && fromIso > toIso ? '"From" is after "To".' : null;
  // A "To" still ahead of now (e.g. end of today) keeps the list live; only a past "To" freezes it.
  const fixedRange = !!toIso && toIso <= nowIso;

  const query = useMemo<EventQuery>(() => ({
    camera: camera?.slug || cameraFilter || undefined, activity: activity || undefined, from: fromIso, to: toIso, limit: PAGE_SIZE,
  }), [camera?.slug, cameraFilter, activity, fromIso, toIso]);

  // Every filter change starts a new list; a response for an older filter is dropped.
  const generation = useRef(0);
  const running = useRef(new Set<number>());

  const loadFirst = useCallback(async (merge: boolean) => {
    const gen = generation.current;
    if (running.current.has(gen)) return;
    running.current.add(gen); setRefreshing(true);
    try {
      const page = await fetchEvents(query);
      if (gen !== generation.current) return;
      remember(page.events);
      setEvents(prev => mergePages(page.events, merge && prev ? prev : []));
      if (!merge || !eventsRef.current?.length) setNextBefore(page.next_before);
      setErr(null); setUpdatedAt(new Date());
    } catch (e: unknown) {
      if (gen !== generation.current) return;
      setErr(e instanceof ApiError ? e.message : 'Events could not be loaded.');
      if (!merge) setEvents([]);
    } finally {
      running.current.delete(gen);
      if (gen === generation.current) setRefreshing(false);
    }
  }, [query, remember]);

  useEffect(() => {
    generation.current += 1;
    setEvents(null); setNextBefore(null); setLoadingMore(false); setUpdatedAt(null); setErr(null);
    if (rangeError) { setRefreshing(false); return; }
    void loadFirst(false);
    return () => { generation.current += 1; };
  }, [loadFirst, rangeError]);

  // Chained polling cannot pile up requests. Pausing preserves the rows being
  // reviewed; changing filters still loads their first page immediately.
  useEffect(() => {
    if (rangeError || fixedRange) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      if (!alive) return;
      if (!pausedRef.current && document.visibilityState !== 'hidden') await loadFirst(true);
      if (alive) timer = setTimeout(poll, VIEW_POLL_MS);
    };
    timer = setTimeout(poll, VIEW_POLL_MS);
    return () => { alive = false; clearTimeout(timer); };
  }, [loadFirst, rangeError, fixedRange]);

  async function loadOlder() {
    if (!nextBefore || loadingMore || rangeError) return;
    setPaused(true);
    const gen = generation.current;
    setLoadingMore(true);
    try {
      const page = await fetchEvents({ ...query, before: nextBefore });
      if (gen !== generation.current) return;
      remember(page.events);
      setEvents(prev => mergePages(prev || [], page.events));
      setNextBefore(page.next_before);
    } catch (e: unknown) {
      if (gen === generation.current) setErr(e instanceof ApiError ? e.message : 'Older events could not be loaded.');
    } finally {
      if (gen === generation.current) setLoadingMore(false);
    }
  }

  const clear = () => { setCameraFilter(''); setActivity(''); setFrom(''); setTo(''); };
  const filtered = !!(cameraFilter || activity || from || to);
  const showZone = true;
  // The last column plays a clip, or — for an Entry / Exit crossing — says which way it went.
  const showAction = canPlayback || !!events?.some(isEntryExit);
  const columns = 4 + (camera ? 0 : 1) + (showAction ? 1 : 0);

  return (
    <div className="fade">
      {camera && <div className="page-head">
        <div className="page-head-l">
          <button className="btn-ghost btn-sm" onClick={onBack} style={{ marginBottom: 'var(--s3)' }}>← All cameras</button>
          <h2 className="aev-view-title">{camera.name} <span className="aev-mono aev-dim">{camera.slug}</span></h2>
          <div className="aev-configured" style={{ marginTop: 'var(--s2)' }}>
            <span className="aev-label">Configured</span>
            <div className="aev-chips">
              {activities.map(a => <ActivityChip key={a.key} label={a.label} color={a.color} />)}
            </div>
          </div>
        </div>
      </div>}

      <div className="panel">
        <div className="panel-head">
          <div className="panel-head-l">
            <div>
              <div className="panel-title">{camera ? 'Camera events' : 'Event log'}</div>
              <div className="panel-sub">Newest first · {events?.length ?? 0} loaded{filtered ? ' · filtered' : ' · all retained events'}</div>
            </div>
          </div>
          <div className="panel-actions aev-log-actions">
            <span className="hint" role="status">{refreshing ? 'Updating…' : err ? 'Update failed' : fixedRange ? 'Fixed time range' : paused ? 'Updates paused' : 'Auto-refresh every 10s'}
              {updatedAt && ` · Updated ${updatedAt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })}`}</span>
            {!fixedRange && <button className="btn-ghost btn-sm" aria-pressed={paused} onClick={() => setPaused(v => !v)}>{paused ? 'Resume updates' : 'Pause updates'}</button>}
            <button className="btn-ghost btn-sm" aria-expanded={showSummary} onClick={() => setShowSummary(v => !v)}>{showSummary ? 'Hide charts' : 'Show charts'}</button>
            <button className="btn-ghost btn-sm" disabled={refreshing || !!rangeError} onClick={() => { setSummaryRevision(n => n + 1); void loadFirst(events != null); }}>Refresh events</button>
          </div>
        </div>
        <div className="panel-body" style={{ paddingBottom: 0 }}>
          <div className="ss-filters aev-filters" role="group" aria-label="Event filters">
            {!camera && <label className="ss-field">
              <span className="ss-field-label">Camera</span>
              <select value={cameraFilter} aria-label="Camera" onChange={e => setCameraFilter(e.target.value)}>
                <option value="">All cameras</option>
                {cameraOptions.map(c => <option key={c.slug} value={c.slug}>{c.name}</option>)}
              </select>
            </label>}
            <label className="ss-field">
              <span className="ss-field-label">Activity</span>
              <select value={activity} onChange={e => setActivity(e.target.value)} aria-label="Activity">
                <option value="">All activities</option>
                {activities.map(a => <option key={a.key} value={a.key}>{a.label}</option>)}
              </select>
            </label>
            <div className="ss-field aev-dt-field">
              <span className="ss-field-label">From</span>
              <HeatmapDateTimeField label="From" value={from} onChange={setFrom} available={null} legend={false} />
            </div>
            <div className="ss-field aev-dt-field">
              <span className="ss-field-label">To</span>
              <HeatmapDateTimeField label="To" value={to} onChange={setTo} available={null} legend={false} defaultTime="23:59" />
            </div>
            <div className="ss-field">
              <span className="ss-field-label">Quick range</span>
              <div className="aev-quick-ranges">
                {QUICK_RANGES.map(r => <button key={r.label} type="button" className="btn-ghost btn-sm"
                  onClick={() => { setFrom(toLocalInput(r.from())); setTo(''); }}>{r.label}</button>)}
              </div>
            </div>
            {filtered && (
              <div className="ss-field" style={{ justifyContent: 'flex-end' }}>
                <button className="btn-ghost btn-sm" onClick={clear}>Clear filters</button>
              </div>
            )}
          </div>
          {(rangeError || err) && <div className="aev-error" role="alert">{rangeError || err}</div>}
        </div>
        {showSummary && <EventSummary query={query} paused={paused} revision={summaryRevision} invalid={!!rangeError} />}
        <div className="panel-body flush" style={{ marginTop: 'var(--s4)' }}>
          <div className="table-wrap aev-log-table" tabIndex={0} aria-label="Recorded events">
            <table>
              <thead>
                <tr>
                  <th style={{ width: 130 }}>Time</th>
                  {!camera && <th>Camera</th>}
                  <th>Activity</th>
                  {showZone && <th>Zone</th>}
                  <th style={{ width: 110 }}>Duration</th>
                  {showAction && <th style={{ width: 150 }}>Recording / direction</th>}
                </tr>
              </thead>
              <tbody>
                {events == null && !rangeError && [0, 1, 2].map(i => (
                  <tr key={i}><td colSpan={columns}><span className="skel" style={{ width: '50%' }} /></td></tr>
                ))}
                {events != null && !events.length && !err && !rangeError && (
                  <tr><td colSpan={columns} style={{ padding: 0 }}>
                    <div className="emptystate" style={{ border: 'none', borderRadius: 0 }}>
                      <div className="glyph">◇</div>
                      <h4>No events recorded</h4>
                      <p>{filtered ? 'Nothing matches these filters.' : 'Configured activities have not raised an event yet.'}</p>
                    </div>
                  </td></tr>
                )}
                {!rangeError && events?.map(ev => {
                  const { time, date } = fmtEventTime(ev.started_at);
                  return (
                    <tr key={ev.id} data-event-id={ev.id}>
                      <td>
                        <div className="aev-mono" style={{ fontSize: 12.5 }}>{time}</div>
                        <div className="aev-dim" style={{ fontSize: 10.5 }}>{date || 'Today'}</div>
                      </td>
                      {!camera && <td><strong>{ev.camera.name}</strong></td>}
                      <td><ActivityChip label={ev.activity.label} color={ev.activity.color} /></td>
                      {showZone && <td>{ev.zone || <span className="aev-dim">Whole frame</span>}</td>}
                      <td>
                        {ev.ended_at
                          ? <span className="aev-mono">{fmtEventDuration(ev.duration_s) || '—'}</span>
                          : <span className="aev-dim">—</span>}
                      </td>
                      {showAction && (
                        <td style={{ textAlign: 'right' }}>
                          {isEntryExit(ev) ? <CrossingLabel ev={ev} /> : canPlayback && (
                            <button className="btn-ghost btn-sm" onClick={() => onOpenPlayback(ev)}>▶ Open Playback</button>
                          )}
                        </td>
                      )}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
        {nextBefore && !rangeError && (
          <div className="panel-foot" style={{ display: 'flex', justifyContent: 'center' }}>
            <button className="btn-ghost btn-sm" onClick={loadOlder} disabled={loadingMore}>
              {loadingMore ? 'Loading…' : 'Load older events'}
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
