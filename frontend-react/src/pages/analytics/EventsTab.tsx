/** Events are reviewed in one chronological log. Camera summaries and crossing
 * analytics have their own views, so the same alerts are not repeated down the page. */
import { useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useAuth } from '@/lib/auth';
import { ViewTransition } from '@/components/ViewTransition';
import { eventClip, type AiEvent, type EventClip } from '@/lib/aiEvents';
import { EventClipModal } from '@/pages/smartsearch/EventClipModal';
import { CameraEventCard } from './events/CameraEventCard';
import { CameraEventsView } from './events/CameraEventsView';
import { EntryExitAnalytics } from './events/EntryExitAnalytics';
import { useEventsOverview } from './events/useEventsOverview';
import './events/events.css';

type EventView = 'log' | 'cameras' | 'crossings';

export function EventsTab({ onOpenConfig }: { onOpenConfig: () => void }) {
  const [params, setParams] = useSearchParams();
  const { me } = useAuth();
  const canPlayback = me?.permissions?.playback_search === true;
  const { data, error, fresh, refresh } = useEventsOverview();
  const [search, setSearch] = useState('');
  const [clip, setClip] = useState<EventClip | null>(null);
  const openPlayback = (ev: AiEvent) => setClip(eventClip(ev));
  const view = (['log', 'cameras', 'crossings'].includes(params.get('event_view') || '')
    ? params.get('event_view') : 'log') as EventView;
  const openSlug = params.get('cam');
  const setView = (nextView: EventView) => {
    const next = new URLSearchParams(params); next.delete('cam');
    if (nextView === 'log') next.delete('event_view'); else next.set('event_view', nextView);
    setParams(next);
  };
  const setOpen = (slug: string | null) => {
    const next = new URLSearchParams(params);
    next.set('event_view', 'cameras');
    if (slug) next.set('cam', slug); else next.delete('cam');
    setParams(next);
  };
  const cards = [...(data?.cameras ?? [])].sort((a, b) =>
    a.camera.name.localeCompare(b.camera.name, undefined, { numeric: true, sensitivity: 'base' })
    || a.camera.slug.localeCompare(b.camera.slug));
  const q = search.trim().toLowerCase();
  const shown = cards.filter(c => !q || c.camera.name.toLowerCase().includes(q)
    || c.camera.slug.toLowerCase().includes(q) || c.activities.some(a => a.label.toLowerCase().includes(q)));
  const card = cards.find(c => c.camera.slug === openSlug);

  if (error?.kind === 'denied') return <div className="emptystate">
    <div className="glyph">⊘</div><h4>AI events are not available to your role</h4>
    <p>Ask an administrator to grant your role the AI Analytics permission.</p>
  </div>;

  return <ViewTransition view={`events:${view}:${openSlug ?? ''}`}><div className="aev-workspace">
    <div className="aev-workspace-head">
      <p className="lede">Review recorded activity, find its camera and time, then open the recording.</p>
      <div className="aev-view-switch" role="group" aria-label="Events views">
        {([{ key: 'log', label: 'Event log' }, { key: 'cameras', label: 'By camera' },
          { key: 'crossings', label: 'Entry / Exit' }] as const).map(item =>
          <button key={item.key} className={`btn-ghost btn-sm${view === item.key ? ' active' : ''}`}
            aria-pressed={view === item.key} onClick={() => setView(item.key)}>{item.label}</button>)}
      </div>
    </div>
    {error?.kind === 'unreachable' && <div className="aev-connection-error" role="alert">
      Camera summaries could not be refreshed.{data ? ' Showing the last loaded summaries.' : ''}
      <button className="btn-ghost btn-sm" onClick={refresh}>Retry summaries</button>
    </div>}
    {openSlug ? card ? <CameraEventsView key={openSlug} card={card} canPlayback={canPlayback}
      onOpenPlayback={openPlayback} onBack={() => setOpen(null)} />
      : !data && !error ? <div className="skel" style={{ height: 240 }} />
      : <div className="emptystate"><h4>Camera summary unavailable</h4>
        <p>This camera may no longer have AI activities configured.</p>
        <button className="btn-ghost btn-sm" onClick={() => setView('log')}>Open event log</button></div>
    : view === 'log' ? <CameraEventsView cards={cards} canPlayback={canPlayback} onOpenPlayback={openPlayback} />
    : view === 'crossings' ? <EntryExitAnalytics cards={data ? cards : null} onOpenConfig={onOpenConfig} />
    : <>
      <div className="aev-camera-toolbar">
        <div><strong>Camera overview</strong><div className="panel-sub">{data ? `${shown.length} of ${cards.length} configured cameras · alphabetical order` : 'Loading cameras…'}</div></div>
        <label>Find a camera or activity<input type="search" value={search} onChange={e => setSearch(e.target.value)} placeholder="Camera name or activity…" /></label>
      </div>
      {!data ? !error && <div className="aev-grid">{[0, 1].map(i => <div key={i} className="skel" style={{ height: 180 }} />)}</div>
        : !cards.length ? <div className="emptystate"><div className="glyph">◇</div><h4>No camera has AI analytics configured</h4>
          <p>Add an activity in camera configuration to start collecting events.</p><button className="btn-ghost btn-sm" onClick={onOpenConfig}>Open Configuration</button></div>
        : !shown.length ? <div className="emptystate"><h4>No matching cameras</h4><p>Try another camera name or activity.</p><button className="btn-ghost btn-sm" onClick={() => setSearch('')}>Clear search</button></div>
        : <div className="aev-grid">{shown.map(c => <CameraEventCard key={c.camera.slug} card={c} fresh={fresh}
          canPlayback={canPlayback} onOpenPlayback={openPlayback} onOpen={() => setOpen(c.camera.slug)} />)}</div>}
    </>}
    {clip && <EventClipModal cam={clip.cam} whenMs={clip.whenMs} before={clip.before}
      after={clip.after} label={clip.label} onClose={() => setClip(null)} />}
  </div></ViewTransition>;
}
