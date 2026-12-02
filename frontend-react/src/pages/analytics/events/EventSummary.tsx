import { useEffect, useRef, useState } from 'react';
import { motion, useReducedMotion } from 'motion/react';
import { fetchEventsSummary, type EventQuery, type EventsSummary } from '@/lib/aiEvents';
import { Stat } from '../Stat';
import { bucketWords } from './EntryExitChart';
import './eventSummary.css';

const fullTime = (iso: string) => new Date(iso).toLocaleString([], { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false });
const clock = (iso: string) => new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
const count = (n: number) => n.toLocaleString();
const events = (n: number) => `${count(n)} ${n === 1 ? 'event' : 'events'}`;
/** "7 Nov 2026, 08:00 – 09:00" when both ends fall on the same day, else both in full. */
function span(startIso: string, endIso: string) {
  const a = new Date(startIso), b = new Date(endIso);
  const sameDay = a.toDateString() === new Date(b.getTime() - 1).toDateString();
  return sameDay ? `${fullTime(startIso)} – ${b.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false })}` : `${fullTime(startIso)} – ${fullTime(endIso)}`;
}

export function EventSummary({ query, paused, revision, invalid }: {
  query: EventQuery; paused: boolean; revision: number; invalid: boolean;
}) {
  const reducedMotion = useReducedMotion();
  const [data, setData] = useState<EventsSummary | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [picked, setPicked] = useState<number | null>(null);
  const [retry, setRetry] = useState(0);
  const pausedRef = useRef(paused); pausedRef.current = paused;
  const current = useRef(0);
  const { camera, activity, from, to } = query;
  useEffect(() => {
    const generation = ++current.current;
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    setData(null); setError(''); setPicked(null);
    if (invalid) { setLoading(false); return; }
    async function load() {
      setLoading(true);
      try {
        const result = await fetchEventsSummary({ camera, activity, from, to });
        if (!alive || current.current !== generation) return;
        setData(result); setError('');
      } catch (e) {
        if (alive && current.current === generation) setError(e instanceof Error ? e.message : 'Summary could not be loaded');
      } finally {
        if (alive && current.current === generation) {
          setLoading(false);
          if (!to) timer = setTimeout(poll, 30_000);
        }
      }
    }
    function poll() {
      if (!alive) return;
      if (pausedRef.current || document.visibilityState === 'hidden') timer = setTimeout(poll, 30_000);
      else void load();
    }
    void load();
    return () => { alive = false; current.current++; clearTimeout(timer); };
  }, [camera, activity, from, to, revision, retry, invalid]);
  if (invalid) return null;
  const maximum = Math.max(1, ...(data?.buckets.map(b => b.count) ?? []));
  const selected = data?.buckets[picked ?? -1];
  const busiestIdx = data ? data.buckets.findIndex(b => b.count === maximum) : -1;
  const busiest = data?.buckets[busiestIdx];
  const unit = data ? bucketWords(data.bucket_seconds) : '';
  return <motion.section className="aev-summary" aria-label="Event charts and totals"
    initial={reducedMotion ? false : { opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }}
    transition={{ duration: reducedMotion ? 0 : 0.22 }}>
    <div className="aev-summary-heading">
      <div><strong>Event summary</strong><div className="hint">{from ? 'All matching events in the chosen range' : 'The last 24 hours of matching events (set a start date for longer)'}, across every page. Counts are events, not unique people or incidents.</div></div>
      <span className="hint">{loading ? 'Updating summary…' : data ? `As of ${clock(data.generated_at)}${paused ? ' · Updates paused' : to ? '' : ' · Refreshes every 30s'}` : ''}</span>
    </div>
    {error && <div role="alert" className="aev-summary-error">Summary unavailable: {error}{data && ' · Last successful totals shown.'}
      <button className="btn-ghost btn-sm" onClick={() => setRetry(n => n + 1)}>Retry summary</button></div>}
    {!data ? loading && <div className="skel" style={{ height: 180 }} aria-label="Loading event summary" /> : <>
      <div className="aev-summary-metrics">
        <Stat label="Matching events" value={count(data.total)} />
        <Stat label="Cameras with events" value={count(data.camera_count)} />
        <Stat label="Activity types" value={count(data.activity_count)} />
        <Stat label="Latest matching event" value={data.latest_at ? fullTime(data.latest_at) : 'None'} text />
      </div>
      <div className="aev-summary-range hint">{fullTime(data.from)} – {fullTime(data.to)} · local time</div>
      {data.total === 0 ? <div className="aev-summary-empty">No events match these filters. Try another camera, activity, or time range.</div> : <>
        <div className="aev-summary-charts">
          <div className="aev-time-chart">
            <h3>Events over time</h3>
            <div className="hint">Each bar is one {unit} — the taller the bar, the more events in that {unit}. Hover or tap a bar to see its count.</div>
            <div className="aev-histogram-frame">
              <div className="aev-histogram-scale" aria-hidden="true"><span>{count(maximum)}</span><span>{count(Math.round(maximum / 2))}</span><span>0</span></div>
              <div className="aev-histogram" role="group" aria-label="Events over time">
                {data.buckets.map((bucket, i) => <button key={bucket.start}
                  className={`aev-histogram-column${picked === i ? ' selected' : ''}${i === busiestIdx ? ' busiest' : ''}`}
                  aria-label={`${span(bucket.start, bucket.end)}: ${events(bucket.count)}${i === busiestIdx ? ' (busiest)' : ''}`}
                  aria-pressed={picked === i} title={`${span(bucket.start, bucket.end)}: ${events(bucket.count)}`}
                  onMouseEnter={() => setPicked(i)} onFocus={() => setPicked(i)} onClick={() => setPicked(i)}>
                  <motion.span initial={reducedMotion ? false : { height: 0 }}
                    animate={{ height: `${bucket.count / maximum * 100}%` }}
                    transition={{ duration: reducedMotion ? 0 : 0.35, delay: reducedMotion ? 0 : Math.min(i * 0.012, 0.15) }}
                    style={{ minHeight: bucket.count ? 3 : 0 }} />
                </button>)}
              </div>
            </div>
            <div className="aev-histogram-axis"><span>{fullTime(data.buckets[0].start)}</span><span>{fullTime(data.buckets[data.buckets.length - 1].end)}</span></div>
            <div className="aev-histogram-detail" aria-live="polite">
              {selected
                ? <><strong>{span(selected.start, selected.end)}</strong> · {events(selected.count)}{picked === busiestIdx ? ' · busiest' : ''}</>
                : busiest && <><span className="aev-busiest-key" aria-hidden="true" />Busiest {unit}: <strong>{span(busiest.start, busiest.end)}</strong> with {events(busiest.count)}</>}
            </div>
          </div>
          <div className="aev-type-chart"><h3>Events by activity ({data.activity_count})</h3>
            <div className="aev-type-bars">{data.activities.map(a => <div key={a.key} className="aev-type-row">
              <div><span title={a.label}>{a.label}</span><strong>{count(a.count)}</strong></div>
              <div className="aev-type-track"><motion.span initial={reducedMotion ? false : { width: 0 }}
                animate={{ width: `${a.count / data.total * 100}%` }} transition={{ duration: reducedMotion ? 0 : 0.35 }}
                style={{ background: a.color }} /></div>
              <span className="hint">{(a.count / data.total * 100).toFixed(1)}% of matching events</span>
            </div>)}</div>
          </div>
        </div>
        <details className="aev-camera-breakdown"><summary>Camera breakdown ({data.cameras.length})</summary>
          <div className="table-wrap"><table aria-label="Events by camera"><thead><tr><th>Camera</th><th>Events</th><th>Share of matching events</th></tr></thead>
            <tbody>{data.cameras.map(c => <tr key={c.slug}><td>{c.name}</td><td>{count(c.count)}</td><td>{(c.count / data.total * 100).toFixed(1)}%</td></tr>)}</tbody></table></div>
        </details>
      </>}
    </>}
  </motion.section>;
}
