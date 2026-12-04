/**
 * Stale analytics saves are refused, not applied (docs/features/analytics-stale-save.md), as the tabs show it:
 *   - each tab builds its draft from the config it loads on mount and saves with THAT load's revision (AC11);
 *   - a save refused as stale (412) keeps the draft and offers Reload / Keep editing (AC9);
 *   - the recording-off refusal (409) is still a plain message, never the reload prompt (AC8);
 *   - one operator saving zones, then switching to AI Config and saving activities, is never refused (AC10);
 *   - a config that failed to load cannot be saved over.
 *
 * The API is a small fake that keeps one config and its revision, and refuses an If-Match that is not current —
 * the same rule the backend applies (services/analytics/analytics_revision.py).
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const toast = vi.fn();
vi.mock('@/components/Toast', () => ({ useToast: () => toast }));
vi.mock('@/components/PolygonEditor', () => ({ PolygonEditor: () => null }));
vi.mock('../analytics/PreviewModal', () => ({ PreviewModal: () => null }));
vi.mock('../analytics/ActivityRow', () => ({
  ActivityRow: ({ act, onRemove }: any) => <div>{act.type} <button onClick={onRemove}>remove {act.type}</button></div>,
}));

const RECORDING_OFF = 'Turn on recording first: AI events without a recording have no frame to review.';
const rev = (n: number) => n.toString(16).padStart(16, '0');

const server = {
  config: {} as any,
  n: 1,
  gets: 0,
  puts: [] as { ifMatch: string | undefined; body: any }[],
  failLoad: false,
  refuseRecording: false,
  /** Someone else saves in another window. */
  changeElsewhere(config: any) { server.config = config; server.n += 1; },
};

vi.mock('@/lib/api', async (orig) => {
  const real = await orig<typeof import('@/lib/api')>();
  return {
    ...real,
    apiFetch: async (path: string, opts?: RequestInit) => {
      if (path === '/cameras/analytics/types') {
        return [{ key: 'restricted_zone_entry', label: 'Restricted zone', color: '#ff0000', sort_order: 0,
                  status: 'available', zone_rule: 'optional', params_schema: [] }];
      }
      if (path === '/cameras/c1' && !opts) {
        server.gets += 1;
        if (server.failLoad) throw new real.ApiError(503, 'Database unavailable', 'Database unavailable');
        return { analytics_config: server.config, analytics_revision: rev(server.n) };
      }
      if (path === '/cameras/c1/analytics' && opts?.method === 'PUT') {
        const ifMatch = (opts.headers as Record<string, string> | undefined)?.['If-Match'];
        const body = JSON.parse(String(opts.body));
        server.puts.push({ ifMatch, body });
        if (ifMatch !== `"${rev(server.n)}"`) {
          throw new real.ApiError(412, { code: 'analytics_stale', error: 'changed elsewhere', current_revision: rev(server.n) },
            'changed elsewhere');
        }
        if (server.refuseRecording) throw new real.ApiError(409, RECORDING_OFF, RECORDING_OFF);
        server.config = body;
        server.n += 1;
        return { analytics_config: server.config, analytics_revision: rev(server.n) };
      }
      throw new Error(`unexpected ${opts?.method || 'GET'} ${path}`);
    },
  };
});

import { AiTab } from './AiTab';
import { AnalyticsTab } from './AnalyticsTab';
import { STALE_TEXT } from '../analytics/StaleSavePrompt';

const DOCK = { kind: 'zone', name: 'Dock', color: '#00ff00', points: [[0, 0], [1, 0], [1, 1]] };
const YARD = { kind: 'zone', name: 'Yard', color: '#0000ff', points: [[0, 0], [1, 0], [0, 1]] };
const ACTIVITY = { type: 'restricted_zone_entry', regions: ['z1'], params: {} };

/** The camera prop deliberately disagrees with the server: the tabs must ignore it for their draft. */
const camera: any = {
  id: 'c1', slug: 'gate', name: 'Gate', recording: true, recording_schedule: null,
  search_indexing: false, search_domains: [], motion_detection: false,
  analytics_config: { regions: { old: { ...DOCK, name: 'From the prop' } }, activities: [] },
  analytics_revision: 'ffffffffffffffff',
};

const zoneNames = () => (screen.queryAllByLabelText('Zone name') as HTMLInputElement[]).map(i => i.value);
const saveZones = () => screen.getByRole('button', { name: 'Save zones' }) as HTMLButtonElement;
const saveActs = () => screen.getByRole('button', { name: 'Save configuration' }) as HTMLButtonElement;

beforeEach(() => {
  toast.mockReset();
  server.config = { regions: { z1: DOCK }, activities: [ACTIVITY] };
  server.n = 1;
  server.gets = 0;
  server.puts = [];
  server.failLoad = false;
  server.refuseRecording = false;
});

describe('a tab drafts from its own load', () => {
  it('seeds from target.load() and saves with that revision, without reading again first', async () => {
    render(<AnalyticsTab camera={camera} onSaved={() => {}} />);
    await waitFor(() => expect(zoneNames()).toEqual(['Dock']));
    expect(screen.queryByDisplayValue('From the prop')).toBeNull();
    fireEvent.click(saveZones());
    await waitFor(() => expect(server.puts).toHaveLength(1));
    expect(server.puts[0].ifMatch).toBe(`"${rev(1)}"`);
    expect(server.gets).toBe(1);                      // the load on mount, and no "fresh read" before the save
    expect(toast).toHaveBeenCalledWith('Zones saved');
  });

  it('can save twice in a row: a save answers with the new revision', async () => {
    render(<AnalyticsTab camera={camera} onSaved={() => {}} />);
    await waitFor(() => expect(zoneNames()).toEqual(['Dock']));
    fireEvent.click(saveZones());
    await waitFor(() => expect(toast).toHaveBeenCalledWith('Zones saved'));
    fireEvent.change(screen.getByLabelText('Zone name'), { target: { value: 'Dock 2' } });
    fireEvent.click(saveZones());
    await waitFor(() => expect(server.puts).toHaveLength(2));
    expect(server.puts[1].ifMatch).toBe(`"${rev(2)}"`);
    expect(screen.queryByText(STALE_TEXT, { exact: false })).toBeNull();
  });

  it('cannot save until the stored config has loaded, and says why', async () => {
    server.failLoad = true;
    render(<AiTab camera={camera} onSaved={() => {}} />);
    expect(await screen.findByText(/Could not load the stored configuration/)).toBeTruthy();
    expect(saveActs().disabled).toBe(true);
    server.failLoad = false;
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await screen.findByText('remove restricted_zone_entry');
    await waitFor(() => expect(saveActs().disabled).toBe(false));
  });
});

describe('a stale save', () => {
  it('keeps the draft and offers Reload, which loads the current config', async () => {
    render(<AnalyticsTab camera={camera} onSaved={() => {}} />);
    await waitFor(() => expect(zoneNames()).toEqual(['Dock']));
    fireEvent.change(screen.getByLabelText('Zone name'), { target: { value: 'My dock' } });
    server.changeElsewhere({ regions: { z1: DOCK, z2: YARD }, activities: [ACTIVITY] });

    fireEvent.click(saveZones());
    expect(await screen.findByText(STALE_TEXT, { exact: false })).toBeTruthy();
    expect(zoneNames()).toEqual(['My dock']);         // the draft is still on screen
    expect(server.config.regions.z1.name).toBe('Dock');   // and nothing was stored
    expect(toast).not.toHaveBeenCalledWith('Zones saved');

    fireEvent.click(screen.getByRole('button', { name: 'Reload' }));
    await waitFor(() => expect(zoneNames()).toEqual(['Dock', 'Yard']));
    expect(screen.queryByText(STALE_TEXT, { exact: false })).toBeNull();
    fireEvent.click(saveZones());
    await waitFor(() => expect(toast).toHaveBeenCalledWith('Zones saved'));
    expect(server.puts.at(-1)!.ifMatch).toBe(`"${rev(2)}"`);
  });

  it('Keep editing hides the prompt, and the next Save is refused again until a reload', async () => {
    render(<AiTab camera={camera} onSaved={() => {}} />);
    await screen.findByText('remove restricted_zone_entry');
    server.changeElsewhere({ regions: { z1: DOCK }, activities: [] });

    fireEvent.click(saveActs());
    await screen.findByText(STALE_TEXT, { exact: false });
    fireEvent.click(screen.getByRole('button', { name: 'Keep editing' }));
    expect(screen.queryByText(STALE_TEXT, { exact: false })).toBeNull();
    expect(screen.getByText('remove restricted_zone_entry')).toBeTruthy();

    fireEvent.click(saveActs());
    await screen.findByText(STALE_TEXT, { exact: false });
    expect(server.puts.map(p => p.ifMatch)).toEqual([`"${rev(1)}"`, `"${rev(1)}"`]);
    expect(server.config.activities).toEqual([]);     // the other person's change survives both attempts
  });

  it('the recording-off refusal (409) is a message, not the reload prompt', async () => {
    server.refuseRecording = true;
    render(<AiTab camera={camera} onSaved={() => {}} />);
    await screen.findByText('remove restricted_zone_entry');
    fireEvent.click(saveActs());
    await waitFor(() => expect(toast).toHaveBeenCalledWith(RECORDING_OFF, 'err'));
    expect(screen.queryByText(STALE_TEXT, { exact: false })).toBeNull();
  });
});

describe('one operator, two tabs', () => {
  it('same_operator_switching_tabs_is_not_refused', async () => {
    // ConfigPage mounts one tab at a time; switching unmounts one and mounts the other.
    const zones = render(<AnalyticsTab camera={camera} onSaved={() => {}} />);
    await waitFor(() => expect(zoneNames()).toEqual(['Dock']));
    fireEvent.change(screen.getByLabelText('Zone name'), { target: { value: 'Loading dock' } });
    fireEvent.click(saveZones());
    await waitFor(() => expect(toast).toHaveBeenCalledWith('Zones saved'));
    zones.unmount();

    render(<AiTab camera={camera} onSaved={() => {}} />);
    await screen.findByText('remove restricted_zone_entry');
    await act(async () => { fireEvent.click(screen.getByText('remove restricted_zone_entry')); });
    fireEvent.click(saveActs());
    await waitFor(() => expect(toast).toHaveBeenCalledWith('Analytics configuration saved'));
    expect(screen.queryByText(STALE_TEXT, { exact: false })).toBeNull();
    expect(server.config).toEqual({ regions: { z1: { ...DOCK, name: 'Loading dock' } }, activities: [] });
  });
});
