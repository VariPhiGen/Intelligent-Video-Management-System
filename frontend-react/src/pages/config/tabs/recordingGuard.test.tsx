/**
 * AI activities require recording (docs/features/ai-requires-recording.md):
 *   - the AI Config tab says so and disables Save while recording is off,
 *     unless the activity list is empty (the way out);
 *   - the Recording tab disables "Off — live only" while the camera, or any
 *     of its PTZ presets, has activities, and says why;
 *   - a camera already off keeps its "Off" selection;
 *   - a stale page that gets the API's 409 shows its message.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const toast = vi.fn();
vi.mock('@/components/Toast', () => ({ useToast: () => toast }));
vi.mock('@/components/PolygonEditor', () => ({ PolygonEditor: () => null }));
vi.mock('../analytics/PreviewModal', () => ({ PreviewModal: () => null }));
vi.mock('../analytics/ActivityRow', () => ({
  ActivityRow: ({ act, onRemove }: any) => (
    <div>{act.type} <button onClick={onRemove}>remove {act.type}</button></div>
  ),
}));
vi.mock('./SubTrackCard', () => ({ SubTrackCard: () => null }));

const api = {
  presets: [] as any[],
  failPut: null as string | null,
};
vi.mock('@/lib/api', () => ({
  apiFetch: async (path: string, opts?: RequestInit) => {
    if (path === '/cameras/analytics/types') {
      return [{ key: 'restricted_zone_entry', label: 'Restricted zone', color: '#ff0000', sort_order: 0,
                status: 'available', zone_rule: 'optional', params_schema: [] }];
    }
    if (path.endsWith('/ptz/presets')) return { presets: api.presets };
    // The AI tab builds its draft from this load (useAnalyticsDraft), not from the camera prop.
    if (path === '/cameras/c1' && !opts) {
      return { analytics_config: { regions: {}, activities: [ACTIVITY] }, analytics_revision: '0123456789abcdef' };
    }
    if (opts?.method === 'PUT' && api.failPut) throw new Error(api.failPut);
    return {};
  },
  apiDownload: async () => {},
  apiBlob: async () => new Blob(),
}));

import { AiTab } from './AiTab';
import { RecordingTab } from './RecordingTab';
import { activitiesBlocked, activityTotal, NEEDS_RECORDING, recordingOffRefusal } from './recordingGuard';

const ACTIVITY = { type: 'restricted_zone_entry', regions: [], params: {} };

function cam(over: Record<string, unknown> = {}) {
  return {
    id: 'c1', slug: 'gate', name: 'Gate', enabled: true, recording: true, recording_schedule: null,
    retention_minutes: null, groom_after_days: null, retention_justification: null,
    search_indexing: false, search_domains: [], motion_detection: false, timelapse_enabled: false,
    ptz_capable: false, analytics_config: { regions: {}, activities: [ACTIVITY] },
    ...over,
  } as any;
}

beforeEach(() => { toast.mockReset(); api.presets = []; api.failPut = null; });

describe('the rule', () => {
  it('blocks activities only when recording is explicitly off', () => {
    expect(activitiesBlocked(false, 1)).toBe(true);
    expect(activitiesBlocked(false, 0)).toBe(false);
    expect(activitiesBlocked(true, 1)).toBe(false);
    expect(activitiesBlocked(undefined, 1)).toBe(false);
  });

  it('counts the camera and its presets, and words the refusal like the API', () => {
    expect(activityTotal({ regions: {}, activities: [ACTIVITY as any] },
                         [{ ai: { zones: 1, tripwires: 0, rules: 2 } }, {}])).toBe(3);
    expect(recordingOffRefusal(0)).toBeNull();
    expect(recordingOffRefusal(1)).toMatch(/^This camera runs 1 AI activity\. Remove them on the AI tab first/);
    expect(recordingOffRefusal(3)).toMatch(/^This camera runs 3 AI activities\./);
  });
});

describe('AI Config tab', () => {
  const save = () => screen.getByRole('button', { name: 'Save configuration' }) as HTMLButtonElement;

  it('says recording is off and disables Save while activities are listed', async () => {
    render(<AiTab camera={cam({ recording: false })} onSaved={() => {}} />);
    await screen.findByText('remove restricted_zone_entry');
    expect(screen.getByRole('alert').textContent).toContain(NEEDS_RECORDING);
    expect(screen.getByRole('link', { name: 'Recording settings' }).getAttribute('href'))
      .toBe('#/cameras/config?cam=c1&tab=recording');
    await waitFor(() => expect(save().disabled).toBe(true));
    expect(screen.getByText('Turn recording on before saving activities')).toBeTruthy();
  });

  it('lets every activity be removed and saved with recording off', async () => {
    render(<AiTab camera={cam({ recording: false })} onSaved={() => {}} />);
    fireEvent.click(await screen.findByText('remove restricted_zone_entry'));
    await waitFor(() => expect(save().disabled).toBe(false));
  });

  it('saves normally with recording on, and notes a schedule', async () => {
    render(<AiTab camera={cam({ recording_schedule: { mode: 'weekly', rules: [] } })} onSaved={() => {}} />);
    await screen.findByText('remove restricted_zone_entry');
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByText(/Recording follows a schedule/)).toBeTruthy();
    await waitFor(() => expect(save().disabled).toBe(false));
  });
});

describe('Recording tab', () => {
  const off = () => screen.getByRole('radio', { name: /Off — live only/ }) as HTMLInputElement;

  it('disables "Off" while the camera has activities, and says why', () => {
    render(<RecordingTab camera={cam()} onSaved={() => {}} />);
    expect(off().disabled).toBe(true);
    expect(screen.getByText(/This camera runs 1 AI activity\./)).toBeTruthy();
  });

  it('counts a PTZ camera\'s preset activities', async () => {
    api.presets = [{ token: '1', name: 'Gate', ai: { zones: 1, tripwires: 0, rules: 2 } }];
    render(<RecordingTab camera={cam({ ptz_capable: true, analytics_config: { regions: {}, activities: [] } })}
                         onSaved={() => {}} />);
    await screen.findByText(/This camera runs 2 AI activities\./);
    expect(off().disabled).toBe(true);
  });

  it('leaves "Off" available with no activities', () => {
    render(<RecordingTab camera={cam({ analytics_config: { regions: {}, activities: [] } })} onSaved={() => {}} />);
    expect(off().disabled).toBe(false);
  });

  it('keeps "Off" selected on a camera already off, and lets it be turned on', () => {
    render(<RecordingTab camera={cam({ recording: false })} onSaved={() => {}} />);
    expect(off().checked).toBe(true);
    expect(off().disabled).toBe(false);
    const on = screen.getByRole('radio', { name: /Continuous 24×7/ }) as HTMLInputElement;
    expect(on.disabled).toBe(false);
  });

  it('shows the API\'s refusal when the page was stale', async () => {
    const msg = 'This camera runs 1 AI activity. Remove them on the AI tab first: AI events without a recording have no frame to review and no clip to play.';
    api.failPut = msg;
    render(<RecordingTab camera={cam({ analytics_config: { regions: {}, activities: [] } })} onSaved={() => {}} />);
    fireEvent.click(off());
    fireEvent.click(screen.getByRole('button', { name: /^Save/ }));
    await waitFor(() => expect(toast).toHaveBeenCalledWith(msg, 'err'));
  });
});
