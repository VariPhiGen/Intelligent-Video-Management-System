/**
 * QualityPage.tsx — /quality: approve or reject manual labels and AI events
 * before anything leaves the appliance.
 *
 * Gated by `qa_review` (nav + every API route, the frame included). The two
 * switches that decide what arrives here are admin-only and live under
 * Administration → Quality review (the Settings link); with both off the page
 * says so instead of showing an empty queue that looks broken.
 *
 * LAYOUT. Two rows above the list: the states with the page's actions, then
 * every filter on one line. The volume guard's and storage notes share one
 * line, so the queue starts as high as it can.
 *
 * Four things this screen must not get wrong.
 *
 *   * THE FRAME IS THE INCIDENT'S, NOT NOW. A manual label shows the still it
 *     was drawn on; an AI event shows the RECORDED frame at the moment it
 *     started. When there is none the page says why (gap, recorder down), and
 *     Approve on a manual label is disabled, because there is nothing to send.
 *   * THE BOX IS PLACED ON THE PAINTED IMAGE. The frame is shown at its natural
 *     aspect inside a wrapper that shrinks to it, so the box's fractions are
 *     fractions of the wrapper and no letterbox arithmetic is needed.
 *   * DECIDED IS NOT SENT. The publish line is separate from the decision and
 *     only says "sent" when the server's outbox does.
 *   * A STALE DECISION IS A CONFLICT, NOT AN OVERWRITE. Every decision carries
 *     the revision on screen; a 409 reloads the item and says who got there
 *     first. Bulk reject sends each item's revision too, and reports the ones
 *     that changed instead of overwriting them.
 *
 * SPEED (slice 2). A or R decides the open item, J and K move through the
 * list; none of them fire while typing. Bulk is REJECT ONLY: an approval can
 * send a frame off the appliance, so each one is looked at on its own. What
 * the volume guard did not queue is said above the list, never dropped
 * silently.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import { ApiError, apiBlob } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { useToast } from '@/components/Toast';
import {
  bulkReject, decideReview, expiryText, exportReviews, getQualityConfig, getReview, humanLabel,
  listReviews, outputLines, publishText, reviewImagePath, skippedText, storageText,
  type QualityConfig, type QualityReview, type ReviewKind, type ReviewPage, type ReviewState,
} from '@/lib/quality';

const PAGE = 50;
const REFRESH_MS = 30_000;
const STATES: [ReviewState, string][] = [['pending', 'To review'], ['approved', 'Approved'], ['rejected', 'Rejected']];
const muted: CSSProperties = { fontSize: 12, color: 'var(--muted)' };

const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : '—');

/** True while the user is typing, when a letter must not decide anything. */
export function isTyping(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  if (!el) return false;
  const tag = el.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el.isContentEditable;
}

/** A single-letter shortcut, ignoring modifiers and typing. */
function shortcut(e: KeyboardEvent): string | null {
  if (e.ctrlKey || e.metaKey || e.altKey || e.repeat || isTyping(e.target)) return null;
  return e.key.length === 1 ? e.key.toLowerCase() : null;
}

/** <input type="datetime-local"> value (local time) → ISO, or '' when empty. */
const localToIso = (v: string) => (v ? new Date(v).toISOString() : '');

/** The frame as an object URL, plus the server's reason when there is none. */
function useFrame(path: string | null): { url: string | null; error: string | null; loading: boolean } {
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    setUrl(null); setError(null);
    if (!path) return;
    let alive = true;
    let obj: string | null = null;
    setLoading(true);
    apiBlob(path)
      .then(b => { if (!alive) return; obj = URL.createObjectURL(b); setUrl(obj); })
      .catch(e => { if (alive) setError(e?.message || 'The frame could not be loaded'); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; if (obj) URL.revokeObjectURL(obj); };
  }, [path]);
  return { url, error, loading };
}

export function Evidence({ review, frame }: {
  review: QualityReview;
  frame: { url: string | null; error: string | null; loading: boolean };
}) {
  if (frame.error) {
    return <div className="qr-frame-missing" role="status">{frame.error}</div>;
  }
  if (!frame.url) return <div className="qr-frame-missing" aria-busy="true">Loading the frame…</div>;
  const b = review.box;
  return (
    <div className="qr-frame">
      <img src={frame.url} alt={`${humanLabel(review.label)} on ${review.camera_slug}`} />
      {b ? (
        <span className="qr-box" data-testid="qr-box" style={{
          left: `${b.x * 100}%`, top: `${b.y * 100}%`,
          width: `${b.width * 100}%`, height: `${b.height * 100}%`,
        }}>
          <span className="qr-box-tag">{humanLabel(review.label)}</span>
        </span>
      ) : null}
    </div>
  );
}

function Row({ r, active, onOpen, checked, onCheck }: {
  r: QualityReview; active: boolean; onOpen: () => void;
  checked?: boolean; onCheck?: (on: boolean) => void;
}) {
  const expiry = r.state === 'pending' ? expiryText(r.expires_at) : null;
  return (
    <div className={`qr-row-wrap${onCheck ? ' selectable' : ''}`}>
      {onCheck && (
        <input type="checkbox" className="qr-row-check" checked={!!checked}
               aria-label={`Select ${humanLabel(r.label)} on ${r.camera_slug}`}
               onChange={e => onCheck(e.target.checked)} />
      )}
      <button type="button" className={`qr-row${active ? ' active' : ''}`} onClick={onOpen}
              aria-current={active ? 'true' : undefined}>
        <span className={`qr-kind qr-kind-${r.kind}`}>{r.kind === 'annotation' ? 'Manual label' : 'AI event'}</span>
        <span className="qr-row-label">{humanLabel(r.label)}</span>
        <span style={muted}>{r.camera_slug} · {when(r.occurred_at)}</span>
        {expiry && <span className={`qr-expiry${expiry === 'Expired' || expiry.endsWith(' h') ? ' soon' : ''}`}>{expiry}</span>}
        {r.state !== 'pending' && <span style={muted}>{r.state === 'approved' ? 'Approved' : 'Rejected'} by {r.decided_by || '—'}</span>}
      </button>
    </div>
  );
}

function Detail({ review, onDecided, onReload }: {
  review: QualityReview;
  onDecided: (r: QualityReview) => void;
  onReload: () => void;
}) {
  const toast = useToast();
  const frame = useFrame(reviewImagePath(review.id));
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState<'approve' | 'reject' | null>(null);
  useEffect(() => { setReason(''); }, [review.id]);

  // Nothing to send if a manual label's frame is gone; an AI event's decision
  // is a record either way.
  const noFrameToSend = review.kind === 'annotation' && !!frame.error;

  const decide = async (decision: 'approve' | 'reject') => {
    setBusy(decision);
    try {
      const next = await decideReview(review.id, {
        decision, revision: review.revision, reason: reason.trim() || undefined,
      });
      toast(decision === 'approve' ? 'Approved' : 'Rejected', 'ok');
      onDecided(next);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        toast(e.message, 'err');
        onReload();
      } else {
        toast((e as Error).message || 'The decision was not saved', 'err');
      }
    } finally {
      setBusy(null);
    }
  };

  // A / R decide the open item. Kept in a ref so the listener, added once,
  // always calls the current closure (reason typed, busy state).
  const keys = useRef<(k: string) => void>(() => {});
  keys.current = (k: string) => {
    if (review.state !== 'pending' || busy) return;
    if (k === 'a' && !noFrameToSend && !frame.loading) decide('approve');
    if (k === 'r') decide('reject');
  };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { const k = shortcut(e); if (k) keys.current(k); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const publish = publishText(review);
  const outputs = review.state === 'pending' ? [] : outputLines(review);
  const ev = review.event;
  return (
    <section className="qr-detail" aria-label="Review item">
      <header className="qr-detail-head">
        <div>
          <div className="qr-detail-title">{humanLabel(review.label)}</div>
          <div style={muted}>
            {review.kind === 'annotation' ? 'Manual label' : 'AI event'} · {review.camera_slug} · {when(review.occurred_at)}
          </div>
        </div>
        <span className={`qr-state qr-state-${review.state}`}>
          {review.state === 'pending' ? 'To review' : review.state === 'approved' ? 'Approved' : 'Rejected'}
        </span>
      </header>

      <Evidence review={review} frame={frame} />
      {!review.box && !frame.error && frame.url && (
        <div style={muted}>{review.kind === 'ai_event' ? 'The detector did not report a box for this event.' : 'No box was stored with this label.'}</div>
      )}
      {review.kind === 'ai_event' && (
        <div style={muted}>
          <span>Recorded frame at the moment the event started.</span>{' '}
          <span>{review.frame_stored
            ? 'Kept with this review.'
            : 'Read from the recording until it is captured, shortly after the event.'}</span>
        </div>
      )}

      <dl className="qr-facts">
        {review.drawn_by && <><dt>Drawn by</dt><dd>{review.drawn_by}</dd></>}
        {ev?.zone && <><dt>Zone</dt><dd>{ev.zone}</dd></>}
        {ev?.object_class && <><dt>Object</dt><dd>{ev.object_class}</dd></>}
        {ev && ev.confidence != null && <><dt>Confidence</dt><dd>{Math.round(ev.confidence * 100)}%</dd></>}
        {review.state === 'pending' && review.expires_at && <><dt>Frame kept until</dt><dd>{when(review.expires_at)}</dd></>}
        {review.state !== 'pending' && <><dt>Decided</dt><dd>{review.decided_by || '—'} · {when(review.decided_at)}</dd></>}
        {review.reason && <><dt>Reason</dt><dd>{review.reason}</dd></>}
      </dl>

      {publish && <div className={`qr-publish qr-publish-${review.publish.state}`} role="status">{publish}</div>}
      {/* What the decision sent, per destination (Administration → Quality
          review → "When a reviewer decides"). Decided is not sent. */}
      {outputs.length > 0 && (
        <ul className="qr-outputs" aria-label="Where this decision was sent">
          {outputs.map((line, i) => {
            const o = review.outputs?.[i];
            return <li key={i} className={`qr-output qr-output-${o?.state || 'note'}`}>{line}</li>;
          })}
        </ul>
      )}
      {review.state !== 'pending' && !outputs.length && !publish && (
        <div style={muted}>Recorded. This decision was not sent anywhere: no destination takes it in the Quality review settings.</div>
      )}

      {review.state === 'pending' && (
        <div className="qr-decide">
          <label style={muted} htmlFor="qr-reason">Reason (optional)</label>
          <textarea id="qr-reason" rows={2} maxLength={1000} value={reason}
                    onChange={e => setReason(e.target.value)}
                    placeholder="What you saw, if it helps the next person" />
          <div className="qr-actions">
            <button type="button" className="btn-primary btn-sm" disabled={!!busy || noFrameToSend || frame.loading}
                    title={noFrameToSend ? 'The frame is gone, so there is nothing to approve' : 'Approve (A)'}
                    aria-keyshortcuts="A"
                    onClick={() => decide('approve')}>
              {busy === 'approve' ? 'Approving…' : 'Approve'}
            </button>
            <button type="button" className="btn-ghost btn-sm" disabled={!!busy} title="Reject (R)"
                    aria-keyshortcuts="R" onClick={() => decide('reject')}>
              {busy === 'reject' ? 'Rejecting…' : 'Reject'}
            </button>
            <span style={muted} className="qr-keys">A approve · R reject · J/K next/previous</span>
          </div>
        </div>
      )}
    </section>
  );
}

export function QualityPage() {
  const toast = useToast();
  const { isAdmin, me } = useAuth();
  const [state, setState] = useState<ReviewState>('pending');
  const [kind, setKind] = useState<'' | ReviewKind>('');
  const [camera, setCamera] = useState('');
  const [label, setLabel] = useState('');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const [page, setPage] = useState<ReviewPage | null>(null);
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<QualityReview | null>(null);
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [bulkBusy, setBulkBusy] = useState(false);
  const [config, setConfig] = useState<QualityConfig | null>(null);
  const [error, setError] = useState<string | null>(null);
  const canExport = isAdmin || me?.permissions?.qa_review_export === true;

  /** Every filter but paging: shared by the list and the export. */
  const filters = useMemo(() => {
    const p: Record<string, string> = { state };
    if (kind) p.kind = kind;
    if (camera) p.camera = camera;
    if (label) p.label = label;
    const since = localToIso(from);
    const until = localToIso(to);
    if (since) p.since = since;
    if (until) p.until = until;
    return p;
  }, [state, kind, camera, label, from, to]);
  const params = useMemo(() => ({ ...filters, limit: String(PAGE), offset: String(offset) }),
    [filters, offset]);

  const load = useCallback(async () => {
    try {
      const next = await listReviews(params);
      setPage(next);
      setError(null);
    } catch (e) {
      setError((e as Error).message || 'The queue could not be loaded');
    }
  }, [params]);

  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    const t = setInterval(load, REFRESH_MS);
    return () => clearInterval(t);
  }, [load]);
  useEffect(() => { getQualityConfig().then(setConfig).catch(() => setConfig(null)); }, []);
  useEffect(() => { setOffset(0); setSelected(null); setChecked(new Set()); }, [filters]);
  // A checked item that left the page (decided elsewhere, paged away) is unchecked.
  useEffect(() => {
    if (!page) return;
    const here = new Set(page.items.filter(r => r.state === 'pending').map(r => r.id));
    setChecked(c => new Set([...c].filter(id => here.has(id))));
  }, [page]);

  const reloadSelected = useCallback(async () => {
    if (!selected) return;
    try { setSelected(await getReview(selected.id)); } catch (e) {
      setSelected(null);
      toast((e as Error).message || 'That item is gone', 'err');
    }
    load();
  }, [selected, load, toast]);

  const onDecided = (r: QualityReview) => {
    setSelected(r);
    load();
  };

  // J / K: next / previous item in the list as shown.
  const nav = useRef<(k: string) => void>(() => {});
  nav.current = (k: string) => {
    const items = page?.items || [];
    if (!items.length || (k !== 'j' && k !== 'k')) return;
    const i = selected ? items.findIndex(r => r.id === selected.id) : -1;
    const next = k === 'j' ? Math.min(items.length - 1, i + 1) : Math.max(0, i < 0 ? 0 : i - 1);
    setSelected(items[next]);
  };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { const k = shortcut(e); if (k) nav.current(k); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const pendingHere = (page?.items || []).filter(r => r.state === 'pending');
  const allChecked = pendingHere.length > 0 && pendingHere.every(r => checked.has(r.id));
  const setOne = (id: string, on: boolean) => setChecked(c => {
    const n = new Set(c);
    if (on) n.add(id); else n.delete(id);
    return n;
  });

  const rejectChecked = async () => {
    const items = pendingHere.filter(r => checked.has(r.id)).map(r => ({ id: r.id, revision: r.revision }));
    if (!items.length) return;
    if (!window.confirm(`Reject ${items.length} item${items.length === 1 ? '' : 's'}? This records a rejection for each one.`)) return;
    setBulkBusy(true);
    try {
      const out = await bulkReject(items);
      const left = out.conflicts.length + out.missing.length;
      toast(left
        ? `Rejected ${out.rejected.length}. ${left} changed or were decided by someone else and were left alone.`
        : `Rejected ${out.rejected.length}`, left ? 'err' : 'ok');
      setChecked(new Set());
      if (selected && out.rejected.includes(selected.id)) reloadSelected(); else load();
    } catch (e) {
      toast((e as Error).message || 'Nothing was rejected', 'err');
    } finally {
      setBulkBusy(false);
    }
  };

  const doExport = async () => {
    try { await exportReviews(filters); } catch (e) {
      toast((e as Error).message || 'The export failed', 'err');
    }
  };

  const off = config && !config.review_annotations && !config.review_ai_events;
  const counts = page?.counts;
  const skipped = skippedText(page?.skipped);
  const storage = storageText(page?.storage);
  const facets = page?.facets;
  return (
    <div className="qr-page">
      <div className="qr-toolbar">
        <div className="tabs page-tabs">
          {STATES.map(([k, l]) => (
            <button type="button" key={k} aria-pressed={state === k} className={`tab${state === k ? ' active' : ''}`}
                    onClick={() => setState(k)}>
              {l}{counts ? ` · ${counts[k]}` : ''}
            </button>
          ))}
        </div>
        <div className="qr-toolbar-actions">
          <button type="button" className="btn-ghost btn-sm" onClick={load}>Refresh</button>
          {canExport && <button type="button" className="btn-ghost btn-sm" onClick={doExport}
                                title="Download these decisions as CSV, with the current filters">Export CSV</button>}
          {isAdmin && <a className="btn-ghost btn-sm" href="#/admin?tab=quality"
                         title="Administration → Quality review">Settings</a>}
        </div>
      </div>
      <div className="qr-filters">
        <select aria-label="Show" value={kind} onChange={e => setKind(e.target.value as '' | ReviewKind)}>
          <option value="">Labels and AI events</option>
          <option value="annotation">Manual labels</option>
          <option value="ai_event">AI events</option>
        </select>
        <select aria-label="Camera" value={camera} onChange={e => setCamera(e.target.value)}>
          <option value="">All cameras</option>
          {facets?.cameras.map(c => <option key={c} value={c}>{c}</option>)}
        </select>
        <select aria-label="Label" value={label} onChange={e => setLabel(e.target.value)}>
          <option value="">All labels</option>
          {facets?.labels.map(l => <option key={l} value={l}>{humanLabel(l)}</option>)}
        </select>
        <span className="qr-range" role="group" aria-label="Time range">
          <input type="datetime-local" aria-label="From" title="From" value={from} onChange={e => setFrom(e.target.value)} />
          <span aria-hidden="true">–</span>
          <input type="datetime-local" aria-label="To" title="To" value={to} onChange={e => setTo(e.target.value)} />
        </span>
        {(kind || camera || label || from || to) && (
          <button type="button" className="btn-ghost btn-xs"
                  onClick={() => { setKind(''); setCamera(''); setLabel(''); setFrom(''); setTo(''); }}>Clear filters</button>
        )}
      </div>

      {off && (
        <div className="qr-note" role="status">
          Nothing is sent to this page yet. {isAdmin
            ? <>Turn it on for manual labels, AI events, or both under <a href="#/admin?tab=quality">Administration → Quality review</a>.</>
            : 'An administrator can turn it on for manual labels, AI events, or both.'}
        </div>
      )}
      {(skipped || storage) && (
        <div className="qr-note qr-note-line" role="status">
          {skipped && <span data-testid="qr-skipped">{skipped}</span>}
          {storage && <span data-testid="qr-storage">{storage}</span>}
        </div>
      )}
      {error && <div className="qr-note qr-note-err" role="alert">{error}</div>}

      <div className="qr-body">
        <div className="qr-list" aria-label="Queue">
          {state === 'pending' && pendingHere.length > 0 && (
            <div className="qr-bulk">
              <label style={muted}>
                <input type="checkbox" checked={allChecked} aria-label="Select every item on this page"
                       onChange={e => setChecked(e.target.checked ? new Set(pendingHere.map(r => r.id)) : new Set())} />
                {' '}{checked.size ? `${checked.size} selected` : 'Select'}
              </label>
              {checked.size > 0 && (
                <button type="button" className="btn-ghost btn-xs" disabled={bulkBusy} onClick={rejectChecked}>
                  {bulkBusy ? 'Rejecting…' : `Reject selected (${checked.size})`}
                </button>
              )}
            </div>
          )}
          {page && page.items.length === 0 && (
            <div style={{ ...muted, padding: 16 }}>
              {state === 'pending' ? 'Nothing is waiting for review.' : `Nothing ${state} yet.`}
            </div>
          )}
          {page?.items.map(r => (
            <Row key={r.id} r={r} active={selected?.id === r.id} onOpen={() => setSelected(r)}
                 checked={checked.has(r.id)}
                 onCheck={r.state === 'pending' ? on => setOne(r.id, on) : undefined} />
          ))}
          {page && page.total > PAGE && (
            <div className="qr-pager">
              <button type="button" className="btn-ghost btn-xs" disabled={offset === 0}
                      onClick={() => setOffset(Math.max(0, offset - PAGE))}>Newer</button>
              <span style={muted}>{offset + 1}–{Math.min(offset + PAGE, page.total)} of {page.total}</span>
              <button type="button" className="btn-ghost btn-xs" disabled={offset + PAGE >= page.total}
                      onClick={() => setOffset(offset + PAGE)}>Older</button>
            </div>
          )}
        </div>
        {selected
          ? <Detail key={`${selected.id}:${selected.revision}`} review={selected} onDecided={onDecided} onReload={reloadSelected} />
          : <div className="qr-detail qr-detail-empty" style={muted}>Pick an item to see its frame and decide. J and K move through the list.</div>}
      </div>

    </div>
  );
}
