/**
 * StepDiscover.tsx — wizard step 1: method cards (ONVIF / manual / CSV /
 * range) and the credential-less scan panel (idle → run → done / error).
 * Ports wzMethod, dscStartScan, wzScanUI/wzScanSummary/wzScanAgain and
 * dscAddManual from the legacy SPA.
 */
import { useState, type Dispatch, type ReactNode, type SetStateAction } from 'react';
import { apiFetch } from '@/lib/api';
import { useToast } from '@/components/Toast';
import { CsvImport } from './CsvImport';
import { parseGps } from '../map/mapHelpers';
import {
  DSC_META, LAWFUL_BASES, complianceReady, dscIsCamera, wzCompliance, wzMeta,
  type AssignState, type Device, type Discovery, type Method,
} from './useDiscovery';

export function StepDiscover({ method, setMethod, cidr, setCidr, disc, assign, setAssign, zones, onAdded, refreshCameras, onDirectImport, onProceed }: {
  method: Method;
  setMethod: (m: Method) => void;
  cidr: string;
  setCidr: (v: string) => void;
  disc: Discovery;
  assign: AssignState;
  setAssign: Dispatch<SetStateAction<AssignState>>;
  zones: string[];
  onAdded: (name: string, id: string) => void;
  refreshCameras: () => void;
  /** CSV bulk import registered these slugs directly — resolve to session cams. */
  onDirectImport: (slugs: string[]) => void;
  /** Advance the wizard — called after a direct manual add registers a camera. */
  onProceed: () => void;
}) {
  const toast = useToast();
  const [manual, setManual] = useState('');
  const [manualName, setManualName] = useState('');
  const [manualBusy, setManualBusy] = useState(false);
  const [search, setSearch] = useState('');
  const isStream = /^rtsps?:\/\//i.test(manual.trim());

  const { scanState, scanJob } = disc;
  const cams = disc.devices.filter(dscIsCamera);
  const errs = cams.filter(d => d.status === 'auth_failed').length;
  // Registered cameras are listed as a rescan dedupe hint — they aren't new
  // finds, so counting them as "found" makes a scan look more fruitful than it
  // was (a re-scan of an existing camera would read "1 camera found").
  const already = cams.filter(d => d.status === 'added').length;
  const pct = scanJob?.total ? Math.round(100 * (scanJob.scanned || 0) / scanJob.total) : 0;

  async function startScan() {
    // ONVIF = zero-config WS-Discovery (no IP range). IP-range = CIDR sweep.
    const range = method === 'range';
    if (range && !cidr.trim()) { toast('Enter an IP range (CIDR) to scan', 'err'); return; }
    try { await disc.startScan(range ? cidr.trim() : undefined); }
    catch (e: any) { toast(e.message, 'err'); }
  }

  // Manual entry accepts either an rtsp:// URL (verified + added directly) or
  // a bare IP (targeted /32 discovery — credentials follow in step 2).
  async function addManual() {
    if (manualBusy) return;
    const v = manual.trim();
    if (!v) { toast('Enter an IP address or an rtsp:// URL', 'err'); return; }
    setManualBusy(true);
    try {
      if (/^rtsps?:\/\//i.test(v)) {
        // Direct rtsp:// add registers immediately — enforce DPDP purpose-binding
        // up front (a bare IP goes to staging and is gated later in Assign).
        if (!complianceReady(assign)) {
          toast('Select a lawful basis and enter a purpose before adding (DPDP)', 'err');
          setManualBusy(false); return;
        }
        const d = await apiFetch<Device>('/discovery/devices/manual', {
          method: 'POST',
          body: JSON.stringify({
            rtsp_url: v, name: manualName.trim() || null, username: null, password: null,
            enabled: true, recording: assign.recording !== 'false',
            zone: assign.zone.trim() || null, metadata: wzMeta(assign),
            ...wzCompliance(assign), verify: true,
          }),
        });
        toast(`${d.name || d.ip} added to relay${d.error ? ' — ' + d.error : ''}`, d.error ? 'err' : 'ok');
        onAdded(d.name || manualName.trim() || d.ip || '', d.id);
        setManual('');
        setManualName('');
        disc.loadDevices();
        refreshCameras();
        // Camera is registered — a manual RTSP add needs no credentials/assign
        // step, so move straight on. Back returns here to add another.
        onProceed();
      } else if (/^\d{1,3}(\.\d{1,3}){3}$/.test(v)) {
        await disc.startScan(v + '/32');  // targeted discovery; creds in step 2
        setMethod('onvif');               // show the scan progress panel
        toast(`Probing ${v}…`, 'ok');
      } else {
        toast('Enter an IPv4 address (e.g. 192.168.2.50) or an rtsp:// URL', 'err');
      }
    } catch (e: any) { toast(e.message, 'err'); }
    finally { setManualBusy(false); }
  }

  const methods: [Method, string, string][] = [
    ['onvif', 'Find cameras on the network', 'Search the local network for cameras.'],
    ['manual', 'Enter an IP or stream URL', 'Find one camera or add a stream directly.'],
    ['csv', 'Import from CSV', 'Add cameras from a spreadsheet.'],
    ['range', 'Scan an IP range', 'Search a specific subnet.'],
  ];

  const mField = (label: string, input: ReactNode) => (
    <label className="wz-field">
      <span>{label}</span>
      {input}
    </label>
  );

  return (
    <div>
      <div className="wz-h">How would you like to find cameras?</div>
      <div className="wz-methods">
        {methods.map(([m, title, sub]) => (
          <button type="button" key={m} className={`wz-method${method === m ? ' active' : ''}`} aria-pressed={method === m} onClick={() => setMethod(m)}>
            <b>{title}</b>
            <span>{sub}</span>
          </button>
        ))}
      </div>

      {/* ONVIF / IP range: scan action + live progress */}
      {(method === 'onvif' || method === 'range') && (
        <div>
          {method === 'range' && (
            <div style={{ maxWidth: 360, marginBottom: 14 }}>
              <label style={{ fontSize: 12, color: 'var(--muted)' }}>IP range (CIDR)</label>
              <input value={cidr} onChange={e => setCidr(e.target.value)} placeholder="192.168.2.0/24"
                style={{ marginTop: 6 }} autoFocus />
            </div>
          )}
          {scanState === 'idle' && (
            <div>
              <button className="btn-primary" style={{ padding: '11px 24px' }} onClick={startScan}>
                {method === 'onvif' ? 'Find cameras' : 'Scan IP range'}
              </button>
              <div className="d-hint" style={{ marginTop: 10 }}>
                {method === 'onvif'
                  ? 'Searches the local network. You can enter credentials after the scan.'
                  : 'WS-Discovery plus a TCP sweep of the range. ONVIF credentials will be collected in the next step.'}
              </div>
            </div>
          )}
          {scanState === 'run' && (
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 11, marginBottom: 10 }}>
                <span style={{ fontSize: 13, color: 'var(--text2)', display: 'flex', alignItems: 'center', gap: 8 }}>
                  <span className="wz-blip" />
                  <span>
                    {scanJob?.auto ? 'Listening for ONVIF cameras' : (scanJob?.phase || 'Scanning network')}…
                    {' '}({scanJob?.scanned ?? 0}/{scanJob?.total || '?'}{scanJob?.auto ? '' : ` on ${scanJob?.cidr || ''}`})
                  </span>
                </span>
                <span style={{ fontFamily: 'var(--mono)', fontSize: 12, color: 'var(--muted)' }}>{pct}%</span>
              </div>
              <div className="wz-bar"><div className="wz-fill" style={{ width: `${pct}%` }} /></div>
            </div>
          )}
          {scanState === 'done' && (
            <div>
            <div className="wz-okbox">
              <span style={{ fontSize: 18, color: 'var(--green)' }}>✓</span>
              <div>
                <div style={{ fontSize: 13, color: 'var(--text)' }}>
                  {cams.length - already} new camera{cams.length - already === 1 ? '' : 's'} found
                  {already > 0 && ` · ${already} already added`}
                  {' · '}{errs} with credential errors
                </div>
                <div style={{ fontSize: 11.5, color: 'var(--muted)', marginTop: 3 }}>Choose Set credentials to connect to discovered cameras</div>
              </div>
              <button className="btn-ghost btn-sm" style={{ marginLeft: 'auto' }} onClick={disc.scanAgain}>Scan again</button>
            </div>
            {cams.length > 0 && <div className="wz-results">
              <label className="wz-field"><span>Search results</span>
                <input value={search} onChange={e => setSearch(e.target.value)} placeholder="Search by address, make or model" />
              </label>
              <div className="wz-result-list">
                {cams.filter(d => [d.ip, d.vendor, d.model, d.status].some(value => String(value || '').toLowerCase().includes(search.toLowerCase()))).map(d => (
                  <div className="wz-result" key={d.id}>
                    <span>{d.ip || 'Unknown address'}</span>
                    <span>{[d.vendor, d.model].filter(Boolean).join(' ') || 'Unknown device'}</span>
                    <span>{d.status === 'added' ? 'Already added' : d.status === 'verified' ? 'Ready' : d.status === 'auth_failed' ? 'Credentials needed' : DSC_META[d.status]?.[2] || d.status}</span>
                  </div>
                ))}
              </div>
            </div>}
            {cams.length === 0 && <p className="wz-sub">No cameras found. Scan again or enter an IP address.</p>}
            </div>
          )}
          {scanState === 'error' && (
            <div role="alert" style={{ color: 'var(--red)', fontSize: 13 }}>Scan error: {scanJob?.error || 'unknown'} <button className="btn-ghost btn-sm" onClick={disc.scanAgain}>Try again</button></div>
          )}
        </div>
      )}

      {/* Manual: IP (targeted discovery) or rtsp:// URL (direct add). An rtsp://
          URL is added straight away, so name + metadata are collected here —
          there's no Assign step for it. A bare IP runs ONVIF discovery, where
          the same metadata carries into the Assign step. */}
      {method === 'manual' && (
        <div style={{ maxWidth: 720 }}>
          <p className="wz-sub">Enter a camera IP to find it, or a stream URL to add it directly.</p>
          <div className="wz-manual-grid">
            {mField('Camera IP or rtsp:// URL', (
              <input value={manual} onChange={e => setManual(e.target.value)}
                onKeyDown={e => { if (e.key === 'Enter') addManual(); }}
                placeholder="192.168.2.50  or  rtsp://192.168.2.50:554/stream1" style={{ marginTop: 6 }} autoFocus />
            ))}
          </div>
          {isStream && <>
          <h3 className="wz-section-title">Camera details</h3>
          <div className="wz-manual-grid">
            {mField('Camera name', (
              <input value={manualName} onChange={e => setManualName(e.target.value)}
                onKeyDown={e => { if (e.key === 'Enter') addManual(); }}
                placeholder="optional — auto-named if left blank" style={{ marginTop: 6 }} />
            ))}
            {mField('Zone / group', (
              <>
                <input list="wz-zones-m" value={assign.zone}
                  onChange={e => setAssign(a => ({ ...a, zone: e.target.value }))}
                  placeholder="e.g. Zone A — Entrance" style={{ marginTop: 6 }} />
                <datalist id="wz-zones-m">{zones.map(z => <option key={z} value={z} />)}</datalist>
              </>
            ))}
          </div>
          <h3 className="wz-section-title">Recording and privacy</h3>
          <div className="wz-manual-grid">
            {mField('Lawful basis (DPDP) — required', (
              <select value={assign.lawful} onChange={e => setAssign(a => ({ ...a, lawful: e.target.value }))} style={{ marginTop: 6 }}>
                <option value="">— select a lawful basis —</option>
                {LAWFUL_BASES.map(b => <option key={b} value={b}>{b}</option>)}
              </select>
            ))}
            {mField('Purpose (DPDP) — required', (
              <input value={assign.purpose} onChange={e => setAssign(a => ({ ...a, purpose: e.target.value }))}
                placeholder="Why this camera records" style={{ marginTop: 6 }} />
            ))}
            {mField('Recording (NVR) default', (
              <select value={assign.recording}
                onChange={e => setAssign(a => ({ ...a, recording: e.target.value as 'true' | 'false' }))} style={{ marginTop: 6 }}>
                <option value="true">On — record continuously</option>
                <option value="false">Off — live only</option>
              </select>
            ))}
          </div>
          <details className="wz-installation"><summary>Installation details (optional)</summary><div className="wz-manual-grid">
            {mField('Installation date', (
              <input type="date" value={assign.installed}
                onChange={e => setAssign(a => ({ ...a, installed: e.target.value }))} style={{ marginTop: 6 }} />
            ))}
            {mField('GPS coordinates', (
              <>
                <input value={assign.gps} onChange={e => setAssign(a => ({ ...a, gps: e.target.value }))}
                  placeholder="optional — 28.6139, 77.2090" style={{ marginTop: 6 }} />
                {assign.gps.trim() !== '' && !parseGps(assign.gps) && (
                  <div style={{ fontSize: 11, color: 'var(--yellow)', marginTop: 3 }}>
                    Enter as "lat, lng" so cameras can auto-place on a georeferenced map.
                  </div>
                )}
              </>
            ))}
          </div></details>
          </>}
          <button className="btn-primary" disabled={manualBusy} onClick={addManual}>
            {manualBusy ? 'Working…' : isStream ? 'Add camera' : 'Find camera'}
          </button>

        </div>
      )}

      {/* CSV bulk import */}
      {method === 'csv' && <CsvImport onImported={onDirectImport} />}
    </div>
  );
}
