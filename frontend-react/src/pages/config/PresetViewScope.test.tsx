/**
 * PresetViewScope — picking which view of a PTZ camera the Zones / AI Config tabs edit.
 *
 * Held still: a fixed camera gets no picker at all, each preset is one chip, and one that watches something says
 * what, a preset the camera lost is not offered, a preset whose zones wait for a check is flagged on its chip,
 * picking a chip reports its token, and the picker says whether the camera's AI follows its presets.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/components/Toast', () => ({ useToast: () => () => {} }));
vi.mock('@/components/AuthImage', () => ({ AuthImg: ({ alt }: any) => <img alt={alt} /> }));
vi.mock('@/lib/api', () => ({ apiFetch: async () => ({ analytics_config: { regions: {}, activities: [] } }) }));

let presets: any[] = [];
vi.mock('@/lib/ptz', () => ({
  ptzApi: {
    presets: async () => ({ presets }),
    archivedViews: async () => ({ archived: [] }),
  },
}));

import { PresetViewScope } from './PresetViewScope';

const GATE = { id: 'a', token: '1', name: 'Gate', ai: { zones: 2, tripwires: 0, rules: 1 }, has_thumbnail: true };
const YARD = { id: 'b', token: '2', name: 'Yard', ai: { zones: 0, tripwires: 0, rules: 0 } };
const camera: any = { id: 'c1', slug: 'dome', name: 'Dome', ptz_capable: true };

function show(view = 'camera', cam = camera) {
  const onView = vi.fn();
  render(
    <PresetViewScope camera={cam} view={view} onView={onView} onSaved={() => {}}>
      {(_c, target) => <div data-testid="editing">{target.label}</div>}
    </PresetViewScope>,
  );
  return onView;
}

describe('PresetViewScope', () => {
  it('shows no picker on a fixed camera', () => {
    presets = [GATE];
    show('camera', { ...camera, ptz_capable: false });
    expect(screen.queryByRole('radiogroup')).toBeNull();
    expect(screen.getByTestId('editing').textContent).toBe('Dome');
  });

  it('offers camera-wide rules and explains where to find preset activities', async () => {
    presets = [GATE, YARD, { id: 'c', token: '3', name: 'Lost', missing_on_camera: true }];
    show();
    expect(await screen.findByRole('radio', { name: /Gate.*2 zones · 1 rule/ })).toBeTruthy();
    expect(screen.getByRole('radio', { name: 'Yard' })).toBeTruthy();
    expect(screen.queryByRole('radio', { name: /Lost/ })).toBeNull();
    expect(screen.getByRole('radio', { name: 'Camera-wide rules' }).getAttribute('aria-checked')).toBe('true');
    expect(screen.getByText('AI follows presets')).toBeTruthy();
    expect(screen.getByText('This camera uses preset rules. Select a preset to view its activities.')).toBeTruthy();
  });

  it('says AI uses camera-wide rules while no preset has a rule', async () => {
    presets = [YARD];
    show();
    await screen.findByRole('radio', { name: /Yard/ });
    expect(screen.getByText('AI uses camera-wide rules')).toBeTruthy();
    expect(screen.queryByText('Select a preset to view its activities.', { exact: false })).toBeNull();
  });

  it('picking a chip reports its token, and the picked preset is the one being edited', async () => {
    presets = [GATE, YARD];
    const onView = show('1');
    const gate = await screen.findByRole('radio', { name: /Gate/ });
    expect(gate.getAttribute('aria-checked')).toBe('true');
    expect((await screen.findByTestId('editing')).textContent).toBe('Gate');
    expect(screen.queryByText('Select a preset to view its activities.', { exact: false })).toBeNull();
    expect(screen.getByRole('button', { name: 'Go to preset' })).toBeTruthy();
    fireEvent.click(screen.getByRole('radio', { name: /Yard/ }));
    expect(onView).toHaveBeenCalledWith('2');
  });

  it('flags a preset whose zones wait for a check on its chip', async () => {
    presets = [{ ...GATE, review: { state: 'review', paused: true, note: 'the view moved', reason: 're-saved' } }];
    show();
    expect(await screen.findByText('⚠ check zones')).toBeTruthy();
  });

  it('says where presets come from when the camera has none', async () => {
    presets = [];
    show();
    expect(await screen.findByText(/This camera has no presets yet/)).toBeTruthy();
  });
});
