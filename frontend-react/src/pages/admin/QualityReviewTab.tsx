/**
 * QualityReviewTab — Administration → Quality review: what the Quality page
 * receives, and the limits on it.
 *
 * Moved here from a dialog on the Quality page (2026-11-14) so every
 * appliance setting lives under Administration, next to Annotation Publishing,
 * which decides where an approved label goes. The Quality page keeps a
 * "Settings" link here for administrators.
 *
 * The form: two switches, the activity checklist, the volume guard's limits,
 * the frame storage limit, how long a waiting manual label is kept, and what a
 * decision sends (DecisionOutputs.tsx). One Save writes all of it.
 *
 * THE CHECKLIST IS WHAT CAMERAS ARE CONFIGURED WITH (GET /quality/activities),
 * not Administration → Activity types. That catalog is the CPU engine's; AI
 * events also come from DeepStream, whose activities are configured on cameras
 * but are not in it, so the catalog offered types nothing ran and missed the
 * ones that did. Ingest refuses an event whose activity is not configured on
 * its camera, so the configured set is exactly what can arrive. A saved key no
 * camera has any more is still listed, ticked and marked, so saving never
 * drops it silently.
 * Numbers are clamped at save, not per keystroke, so a field can be cleared and
 * retyped.
 */
import { useEffect, useState } from 'react';
import { useToast } from '@/components/Toast';
import {
  getQualityConfig, humanLabel, listConfiguredActivities, saveQualityConfig,
  type ConfiguredActivity, type QualityConfig, type RejectOutput,
} from '@/lib/quality';
import { DecisionOutputs } from './DecisionOutputs';

const NO_REJECT: RejectOutput = { enabled: false, destination_id: null, kinds: ['annotation', 'ai_event'] };


export function QualityReviewTab() {
  const toast = useToast();
  const [config, setConfig] = useState<QualityConfig | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [draft, setDraft] = useState<QualityConfig | null>(null);
  const [configured, setConfigured] = useState<ConfiguredActivity[] | null>(null);
  const [chosen, setChosen] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    getQualityConfig().then(setConfig)
      .catch(e => setLoadError((e as Error).message || 'Quality settings could not be loaded'));
    listConfiguredActivities().then(setConfigured).catch(() => setConfigured([]));
  }, []);
  useEffect(() => {
    if (!config) return;
    setDraft(config);
    setChosen(config.ai_activities);
  }, [config]);

  if (loadError) {
    return <div className="panel"><div className="panel-body"><div className="empty">{loadError}</div></div></div>;
  }
  if (!draft || !config) {
    return (
      <div className="panel"><div className="panel-body"><div className="empty">
        <span className="spinner" /><span style={{ marginLeft: 8 }}>Loading…</span>
      </div></div></div>
    );
  }

  // Configured types first, then any saved key no camera has any more.
  const items: (ConfiguredActivity & { gone?: boolean })[] = [
    ...(configured || []),
    ...draft.ai_activities.filter(k => !(configured || []).some(c => c.key === k))
      .map(k => ({ key: k, label: null, cameras: 0, gone: true })),
  ];
  const days = Math.round(draft.review_window_minutes / 1440 * 10) / 10;
  const toggle = (key: string, on: boolean) =>
    setChosen(c => (on ? [...c, key] : c.filter(k => k !== key)));
  const aiOff = !draft.review_ai_events;

  const save = async () => {
    setSaving(true);
    try {
      const reject = draft.on_reject || NO_REJECT;
      if (reject.enabled && !reject.destination_id) {
        toast('Choose a Label Studio destination for rejections, or turn that off', 'err');
        return;
      }
      const saved = await saveQualityConfig({
        ...draft, ai_activities: chosen, on_approve: draft.on_approve || [], on_reject: reject,
        ai_dedupe_minutes: Math.min(1440, Math.max(0, draft.ai_dedupe_minutes || 0)),
        ai_hourly_cap: Math.min(10000, Math.max(1, draft.ai_hourly_cap || 1)),
        evidence_max_mb: Math.min(102400, Math.max(100, draft.evidence_max_mb || 100)),
      });
      setConfig(saved);
      toast('Quality settings saved', 'ok');
    } catch (e) {
      toast((e as Error).message || 'Settings were not saved', 'err');
    } finally {
      setSaving(false);
    }
  };

  const numberField = (label: string, unit: string, value: number, onChange: (v: number) => void,
                       limits: { min: number; max: number; step?: number }, disabled = false) => (
    <label className="qrs-field">
      <span>{label}</span>
      <span className="qrs-unit">
        <input type="number" aria-label={label} min={limits.min} max={limits.max} step={limits.step ?? 1}
               value={value} disabled={disabled} onChange={e => onChange(Number(e.target.value || 0))} />
        <span>{unit}</span>
      </span>
    </label>
  );

  return (
    <div className="qrs">
      <div className="qrs-bar">
        <div>
          <div className="panel-title">Quality review</div>
          <div className="panel-sub">What reviewers check on the Quality page, and what happens after they decide.</div>
        </div>
        <button type="button" className="btn-primary" aria-label="Save quality settings" disabled={saving} onClick={save}>
          {saving ? 'Saving…' : 'Save changes'}
        </button>
      </div>

      <section className="panel">
        <div className="panel-head"><div className="panel-title">What gets reviewed</div></div>
        <div className="panel-body qrs-body">
          <label className="qrs-toggle">
            <span><b>Manual labels</b>
              <span className="qrs-hint">Boxes drawn on playback wait here for a decision before they go anywhere.</span></span>
            <input type="checkbox" role="switch" className="ei-switch" checked={draft.review_annotations}
                   onChange={e => setDraft({ ...draft, review_annotations: e.target.checked })} />
          </label>
          <label className="qrs-toggle">
            <span><b>AI events</b>
              <span className="qrs-hint">New AI activity events wait here for a decision.</span></span>
            <input type="checkbox" role="switch" className="ei-switch" checked={draft.review_ai_events}
                   onChange={e => setDraft({ ...draft, review_ai_events: e.target.checked })} />
          </label>
          {!aiOff && (
            <fieldset className="qrs-activities">
              <legend>Activities <span className="qrs-hint">{chosen.length ? `${chosen.length} selected` : 'None selected, so every activity is reviewed'}</span></legend>
              {configured === null && <span className="qrs-hint">Loading activities…</span>}
              {configured?.length === 0 && items.length === 0 && (
                <span className="qrs-hint">No activity is configured on any camera yet. Add them on a camera's AI Config tab.</span>
              )}
              <div className="qrs-chips">
                {items.map(c => (
                  <label key={c.key} className={`chip-toggle${chosen.includes(c.key) ? ' on' : ''}${c.gone ? ' qrs-gone' : ''}`} title={c.key}>
                    <input type="checkbox" className="sr-only" checked={chosen.includes(c.key)}
                           onChange={e => toggle(c.key, e.target.checked)} />
                    {c.label || humanLabel(c.key)}
                    <span className="qrs-chip-n">{c.gone ? ' · not on any camera now' : ` · ${c.cameras} camera${c.cameras === 1 ? '' : 's'}`}</span>
                  </label>
                ))}
              </div>
            </fieldset>
          )}
        </div>
      </section>

      <section className="panel">
        <div className="panel-head"><div className="panel-title">Limits and storage</div></div>
        <div className="panel-body qrs-body">
          <div className="qrs-fields">
            {numberField('Skip repeats of the same object for', 'min', draft.ai_dedupe_minutes,
              v => setDraft({ ...draft, ai_dedupe_minutes: Math.round(v) }), { min: 0, max: 1440 }, aiOff)}
            {numberField('At most, per activity', 'per hour', draft.ai_hourly_cap,
              v => setDraft({ ...draft, ai_hourly_cap: Math.round(v) }), { min: 1, max: 10000 }, aiOff)}
            {numberField('Keep AI-event frames up to', 'MB', draft.evidence_max_mb,
              v => setDraft({ ...draft, evidence_max_mb: Math.round(v) }), { min: 100, max: 102400, step: 100 })}
            {numberField('Keep undecided manual labels for', 'days', days,
              v => setDraft({ ...draft, review_window_minutes: Math.round(v * 1440) }), { min: 1, max: 90 })}
          </div>
          <p className="qrs-hint qrs-foot">
            Events over the limits are still saved as AI events, just not queued here (0 minutes turns repeat-skipping off).
            When frame storage is full, frames of decided items are removed first.
            {config.storage?.object_store === false ? ' No object store is configured, so frames are kept in the database.' : ''}
          </p>
        </div>
      </section>

      <DecisionOutputs
        approve={draft.on_approve || []} reject={draft.on_reject || NO_REJECT}
        onApprove={on_approve => setDraft({ ...draft, on_approve })}
        onReject={on_reject => setDraft({ ...draft, on_reject })}
        labelSuggestions={(configured || []).map(c => c.key)} />
    </div>
  );
}
