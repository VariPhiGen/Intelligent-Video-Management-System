/**
 * DecisionOutputs — Administration → Quality review → "When a reviewer decides".
 *
 * docs/features/qa-event-review-decision-outputs.md. Two parts:
 *
 *   * Approved: the Kafka and webhook destinations an approval is sent to,
 *     each with its message format (VMS envelope or the QA app's
 *     EventUpdated) and the kinds of item it takes. The QA app's legacy label
 *     feed (the former Annotation Publishing tab) is listed here too, with its
 *     own form, unchanged.
 *   * Rejected: one Label Studio destination that receives a rejected item as
 *     a false-positive sample, in the project mapped to its label.
 *
 * ONE DESTINATION RECORD (D1). A destination added here is an Event
 * integrations destination: brokers, URLs, tokens, retries and rate limits
 * exist once, and its secret is write-only as everywhere else. New
 * destinations start off, as they do on Event integrations, so each row says
 * when nothing will be sent until it is turned on.
 *
 * Nothing here is saved on its own: the parent's Save writes these with the
 * rest of the Quality review settings.
 */
import { useEffect, useState, type ReactNode } from 'react';
import { Modal } from '@/components/Modal';
import { listDestinations, saveDestination, type Destination, type DestinationKind } from '@/lib/eventIntegrations';
import { getQaSink } from '@/lib/qaSink';
import type { ApproveOutput, RejectOutput, ReviewKind } from '@/lib/quality';
import { DestinationEditor, KindIcon, target } from './EventIntegrationsTab';
import { QaSinkTab } from './QaSinkTab';

const KINDS: [ReviewKind, string][] = [['annotation', 'Manual labels'], ['ai_event', 'AI events']];
const APPROVE_KINDS: DestinationKind[] = ['webhook', 'kafka'];
const KIND_NAME: Partial<Record<DestinationKind, string>> = { webhook: 'Webhook', kafka: 'Kafka', labelstudio: 'Label Studio' };
const ALL: ReviewKind[] = ['annotation', 'ai_event'];

type Editing = { kinds: DestinationKind[]; dest: Destination | null; then: (d: Destination) => void };

/** Which kinds of item go to a destination, as two chips. At least one stays on. */
function KindChips({ value, onChange, label }: { value: ReviewKind[]; onChange: (v: ReviewKind[]) => void; label: string }) {
  return (
    <span className="qrd-opt">
      <span className="qrd-opt-l">Sends</span>
      <span role="group" aria-label={label} className="qrs-chips">
        {KINDS.map(([k, name]) => (
          <label key={k} className={`chip-toggle${value.includes(k) ? ' on' : ''}`}>
            <input type="checkbox" className="sr-only" checked={value.includes(k)}
                   disabled={value.length === 1 && value.includes(k)}
                   onChange={e => onChange(e.target.checked ? [...value, k] : value.filter(x => x !== k))} />
            {name}
          </label>
        ))}
      </span>
    </span>
  );
}

/** One destination: what it is, whether it is on, and what it takes. */
function DestRow({ icon, name, sub, on, onTurnOn, actions, children, className = '' }: {
  icon: ReactNode; name: string; sub: string; on: boolean | null; onTurnOn?: () => void;
  actions: ReactNode; children?: ReactNode; className?: string;
}) {
  return (
    <div className={`qrd ${className}`}>
      <div className="qrd-top">
        <span className="qrd-icon">{icon}</span>
        <span className="qrd-name"><b>{name}</b><span>{sub}</span></span>
        {on !== null && <span className={`qrd-pill ${on ? 'on' : 'off'}`}>{on ? 'On' : 'Off'}</span>}
        <span className="qrd-actions">{actions}</span>
      </div>
      {on === false && onTurnOn && (
        <div className="qrd-warn">
          <span>Off: nothing is sent until it is turned on.</span>
          <button type="button" className="btn-ghost btn-xs" onClick={onTurnOn}>Turn on</button>
        </div>
      )}
      {children && <div className="qrd-opts">{children}</div>}
    </div>
  );
}

export function DecisionOutputs({ approve, reject, onApprove, onReject, labelSuggestions }: {
  approve: ApproveOutput[]; reject: RejectOutput;
  onApprove: (v: ApproveOutput[]) => void; onReject: (v: RejectOutput) => void;
  labelSuggestions: string[];
}) {
  const [dests, setDests] = useState<Destination[] | null>(null);
  const [error, setError] = useState('');
  const [legacyOn, setLegacyOn] = useState<boolean | null>(null);
  const [legacyOpen, setLegacyOpen] = useState(false);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [busy, setBusy] = useState(false);

  const loadLegacy = () => getQaSink().then(c => setLegacyOn(!!c.enabled)).catch(() => setLegacyOn(null));
  useEffect(() => {
    listDestinations().then(setDests).catch(e => setError((e as Error).message || 'Destinations could not be loaded'));
    loadLegacy();
  }, []);

  const byId = (id: string | null) => (dests || []).find(d => d.id === id);
  const upsert = (d: Destination) => setDests(list => [...(list || []).filter(x => x.id !== d.id), d]);
  const turnOn = async (d: Destination) => {
    setBusy(true); setError('');
    try { upsert(await saveDestination(d.id, { enabled: true })); }
    catch (e) { setError((e as Error).message || 'Could not turn it on'); }
    finally { setBusy(false); }
  };
  const edit = (d: Destination) => setEditing({ kinds: [d.kind], dest: d, then: upsert });

  const row = (id: string, d: Destination | undefined, children: ReactNode, onRemove: () => void) => d
    ? <DestRow key={id} icon={<KindIcon kind={d.kind} />} name={d.name} sub={`${KIND_NAME[d.kind] || d.kind} · ${target(d)}`}
        on={d.enabled} onTurnOn={busy ? undefined : () => turnOn(d)}
        actions={<>
          <button type="button" className="btn-ghost btn-xs" disabled={busy} onClick={() => edit(d)}>Edit</button>
          <button type="button" className="btn-ghost btn-xs" aria-label={`Remove ${d.name}`} onClick={onRemove}>Remove</button>
        </>}>{children}</DestRow>
    : <DestRow key={id} icon={null} name="Destination removed" className="qrd-gone"
        sub="Deleted in Event Integrations. Remove it here; decisions already queued for it show as not sent."
        on={null} actions={<button type="button" className="btn-ghost btn-xs" aria-label="Remove destination" onClick={onRemove}>Remove</button>} />;

  const approvable = (dests || []).filter(d => APPROVE_KINDS.includes(d.kind) && !approve.some(o => o.destination_id === d.id));
  const studios = (dests || []).filter(d => d.kind === 'labelstudio');
  const newApprove = () => setEditing({ kinds: APPROVE_KINDS, dest: null,
    then: d => { upsert(d); onApprove([...approve, { destination_id: d.id, format: 'vms', kinds: ALL }]); } });

  return (
    <section className="panel">
      <div className="panel-head">
        <div>
          <div className="panel-title">After a decision</div>
          <div className="panel-sub">Send approved items to your own systems, and rejected ones to Label Studio as training samples.</div>
        </div>
      </div>
      <div className="panel-body">
        {error && <div className="banner banner-warn" role="alert" style={{ marginBottom: 12 }}>{error}</div>}
        <div className="qrs-cols">
          <div className="qrs-col" role="group" aria-label="Approved">
            <div className="qrs-col-head"><b>When approved</b><span className="qrs-hint">Sent once to each destination, with the item's frame.</span></div>
            {dests === null && !error && <span className="qrs-hint">Loading destinations…</span>}
            {approve.map((o, i) => {
              const d = byId(o.destination_id);
              return row(o.destination_id, d, <>
                <KindChips label={`Kinds sent to ${d?.name || 'destination'}`} value={o.kinds}
                           onChange={kinds => onApprove(approve.map((x, j) => j === i ? { ...x, kinds } : x))} />
                <label className="qrd-opt">
                  <span className="qrd-opt-l">Format</span>
                  <select aria-label={`Message format for ${d?.name || 'destination'}`} value={o.format}
                          onChange={e => onApprove(approve.map((x, j) => j === i ? { ...x, format: e.target.value as ApproveOutput['format'] } : x))}>
                    <option value="vms">VMS event + frame</option>
                    <option value="qa_event_updated">QA app (EventUpdated)</option>
                  </select>
                </label>
              </>, () => onApprove(approve.filter((_, j) => j !== i)));
            })}
            <DestRow className="qr-legacy" icon={<KindIcon kind="kafka" />} name="QA app — legacy label feed"
              sub="Approved manual labels, in the QA app's review format" on={legacyOn}
              actions={<button type="button" className="btn-ghost btn-xs" onClick={() => setLegacyOpen(true)}>Configure</button>} />
            <div className="qrs-add">
              <select aria-label="Add an approval destination" value="" disabled={!approvable.length}
                      onChange={e => e.target.value && onApprove([...approve, { destination_id: e.target.value, format: 'vms', kinds: ALL }])}>
                <option value="">{approvable.length ? 'Add an existing destination…' : 'No other Kafka or webhook destination'}</option>
                {approvable.map(d => <option key={d.id} value={d.id}>{d.name} ({KIND_NAME[d.kind]})</option>)}
              </select>
              <button type="button" className="btn-ghost btn-sm" onClick={newApprove}>New destination…</button>
            </div>
          </div>

          <div className="qrs-col" role="group" aria-label="Rejected">
            <div className="qrs-col-head"><b>When rejected</b><span className="qrs-hint">Collect false positives to retrain the detector.</span></div>
            <label className="qrs-toggle qrs-toggle-card">
              <span><b>Send rejected items to Label Studio as false positives</b>
                <span className="qrs-hint">Each goes to its label's project, else the default project. Labels with neither are skipped, and the item says so.</span></span>
              <input type="checkbox" role="switch" className="ei-switch" checked={reject.enabled}
                     onChange={e => onReject({ ...reject, enabled: e.target.checked })} />
            </label>
            {reject.enabled && (reject.destination_id
              ? row(reject.destination_id, byId(reject.destination_id),
                  <KindChips label="Kinds sent to Label Studio" value={reject.kinds} onChange={kinds => onReject({ ...reject, kinds })} />,
                  () => onReject({ ...reject, destination_id: null }))
              : <div className="qrs-add">
                  <select aria-label="Label Studio destination" value="" disabled={!studios.length}
                          onChange={e => e.target.value && onReject({ ...reject, destination_id: e.target.value })}>
                    <option value="">{studios.length ? 'Choose a Label Studio…' : 'No Label Studio connected yet'}</option>
                    {studios.map(d => <option key={d.id} value={d.id}>{d.name}</option>)}
                  </select>
                  <button type="button" className="btn-ghost btn-sm" onClick={() => setEditing({
                    kinds: ['labelstudio'], dest: null,
                    then: d => { upsert(d); onReject({ ...reject, destination_id: d.id }); },
                  })}>New Label Studio…</button>
                </div>)}
          </div>
        </div>
      </div>

      {editing && <DestinationEditor kinds={editing.kinds} editing={editing.dest} labelSuggestions={labelSuggestions}
        onClose={() => setEditing(null)} onSaved={d => editing.then(d)} />}
      {legacyOpen && (
        <Modal open width={760} title="QA app — legacy label feed" onClose={() => { setLegacyOpen(false); loadLegacy(); }}>
          <QaSinkTab />
        </Modal>
      )}
    </section>
  );
}
