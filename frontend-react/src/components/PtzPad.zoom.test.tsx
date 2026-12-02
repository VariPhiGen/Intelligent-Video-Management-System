/**
 * The "Wide" vs "1×" flash (2026-10-29). A calibrated camera's zoom chips are 1× / 2× / 4× / Max; an uncalibrated
 * one's are Wide / 25% / 50% / 75% / Tele. Each pad used to start from nothing on every mount and drew the percent
 * set until its first (slow) GET /ptz/status came back — so every sub-tab switch and every live view open flashed
 * "Wide … Tele" on a calibrated camera. The status now lives per camera at module level (usePtzState):
 *
 *   • before the camera's FIRST answer on the page: neutral placeholders — never the percent chips;
 *   • a remount: the known chips straight away, with no request needed to draw them;
 *   • a GetStatus fault: the magnification already known stays (nextPtzState).
 * An uncalibrated camera still gets Wide / Tele, once it has said so.
 */
import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const calls: string[] = [];
let answer: any;
let gate: Promise<void> = Promise.resolve();

vi.mock('@/lib/api', () => ({
  apiFetch: async (path: string) => {
    calls.push(path);
    await gate;
    return answer;
  },
  ApiError: class extends Error {},
}));

import { PtzPad } from './PtzPad';
import { nextPtzState, peekPtzState, resetPtzStates } from '@/lib/ptz';

const caps = { supported: true, continuous: { pan_tilt: true, zoom: true }, absolute: { pan_tilt: true, zoom: true },
               zoom_range: [0, 1] } as any;
const CALIBRATED = {
  status: { pan: 0, tilt: 0, zoom: 0, moving_pan_tilt: null, moving_zoom: null }, held_by: null,
  zoom_scale: { mag: 1, max_mag: 8, measured_to: 8,
                steps: [{ mag: 1, zoom: 0 }, { mag: 2, zoom: 0.3 }, { mag: 4, zoom: 0.6 }, { mag: 8, zoom: 1, max: true }] },
};
const UNCALIBRATED = { status: CALIBRATED.status, held_by: null, zoom_scale: null };

const pad = () => <PtzPad cameraId="c1" caps={caps} speed={0.5} onError={() => {}} />;
const flush = () => act(async () => { await Promise.resolve(); await Promise.resolve(); await Promise.resolve(); });

beforeEach(() => { resetPtzStates(); calls.length = 0; gate = Promise.resolve(); });
afterEach(() => { resetPtzStates(); });

describe('PtzPad zoom chips', () => {
  it('draws placeholders, not Wide…Tele, while a camera has not answered yet', async () => {
    let open!: () => void;
    gate = new Promise(r => { open = r; });
    answer = CALIBRATED;
    render(pad());
    expect(screen.getByTestId('ptz-zchips-pending')).toBeTruthy();
    expect(screen.queryByText('Wide')).toBeNull();
    expect(screen.queryByText('Tele')).toBeNull();
    open();
    await flush();
    expect(screen.getByRole('button', { name: '1×' })).toBeTruthy();
    expect(screen.getByText('Max 8×')).toBeTruthy();
    expect(screen.queryByTestId('ptz-zchips-pending')).toBeNull();
  });

  it('a remount draws the known chips at once — no Wide flash, no request needed', async () => {
    answer = CALIBRATED;
    const first = render(pad());
    await flush();
    expect(screen.getByText('2×')).toBeTruthy();
    first.unmount();

    let open!: () => void;
    gate = new Promise(r => { open = r; });     // the next status is slow: what is drawn meanwhile is the cache
    render(pad());
    expect(screen.getByText('2×')).toBeTruthy();
    expect(screen.queryByText('Wide')).toBeNull();
    expect(screen.queryByTestId('ptz-zchips-pending')).toBeNull();
    open();
    await flush();
  });

  it('an uncalibrated camera gets Wide … Tele once it has answered', async () => {
    answer = UNCALIBRATED;
    render(pad());
    await flush();
    expect(screen.getByText('Wide')).toBeTruthy();
    expect(screen.getByText('Tele')).toBeTruthy();
  });

  it('two pads on one camera share one status', async () => {
    answer = CALIBRATED;
    render(<>{pad()}{pad()}</>);
    await flush();
    expect(calls.filter(c => c.endsWith('/ptz/status'))).toHaveLength(1);
    expect(peekPtzState('c1').loaded).toBe(true);
  });
});

describe('nextPtzState', () => {
  const known = nextPtzState({ reply: null, scale: null, zoomPos: null, loaded: false }, {
    ...CALIBRATED, zoom_scale: { ...CALIBRATED.zoom_scale, mag: 4 },
    status: { ...CALIBRATED.status, zoom: 0.6 },
  } as any);

  it('keeps the magnification and zoom position when GetStatus faults', () => {
    const after = nextPtzState(known, { status: null, held_by: null,
                                        zoom_scale: { ...CALIBRATED.zoom_scale, mag: null } } as any);
    expect(after.scale?.mag).toBe(4);
    expect(after.zoomPos).toBe(0.6);
    const nothing = nextPtzState(known, { status: null, held_by: null, zoom_scale: null } as any);
    expect(nothing.scale?.mag).toBe(4);
  });

  it('takes a fresh answer as it is', () => {
    const after = nextPtzState(known, { ...CALIBRATED } as any);
    expect(after.scale?.mag).toBe(1);
    expect(after.zoomPos).toBe(0);
  });
});
