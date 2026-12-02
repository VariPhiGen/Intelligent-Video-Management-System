/**
 * Scrolling the page past the live picture must not move the camera (KEC 2026-11-06: a plain wheel zoomed it, which
 * paused the patrol as "admin has the camera"). Plain wheel → a hint, no command; Ctrl/⌘ + wheel → one zoom step.
 */
import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/auth', () => ({ useAuth: () => ({ me: { permissions: {} }, isAdmin: true }) }));
vi.mock('@/components/Toast', () => ({ useToast: () => () => {} }));
vi.mock('@/lib/ptz', async (orig) => {
  const real: any = await orig();
  return {
    ...real,
    usePtzCapabilities: () => ({ caps: { supported: true, relative: { pan_tilt: true, zoom: true } } }),
    ptzApi: { ...real.ptzApi, step: vi.fn(async () => ({})) },
  };
});

import { ptzApi } from '@/lib/ptz';
import { PtzClickLayer } from './PtzControl';

const cam = { id: 'c1', slug: 'pt1', metadata: {} } as any;

function wheel(el: Element, init: WheelEventInit) {
  const e = new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaY: 120, ...init });
  act(() => { el.dispatchEvent(e); });
  return e;
}

describe('PtzClickLayer wheel', () => {
  beforeEach(() => { vi.useFakeTimers(); (ptzApi.step as any).mockClear(); });
  afterEach(() => { vi.useRealTimers(); });

  it('a plain wheel scrolls the page and only says how to zoom', () => {
    const { container } = render(<PtzClickLayer cam={cam} />);
    const layer = container.querySelector('.ptz-click-layer')!;
    const e = wheel(layer, {});
    expect(e.defaultPrevented).toBe(false);                     // the page scrolls
    act(() => { vi.advanceTimersByTime(400); });
    expect(ptzApi.step).not.toHaveBeenCalled();
    expect(screen.getByText(/and scroll to zoom the camera/)).toBeTruthy();
    act(() => { vi.advanceTimersByTime(1600); });
    expect(screen.queryByText(/and scroll to zoom the camera/)).toBeNull();
  });

  it('Ctrl + wheel (or a trackpad pinch) zooms the camera, not the page', () => {
    const { container } = render(<PtzClickLayer cam={cam} />);
    const layer = container.querySelector('.ptz-click-layer')!;
    const e = wheel(layer, { ctrlKey: true });
    expect(e.defaultPrevented).toBe(true);
    act(() => { vi.advanceTimersByTime(400); });
    expect(ptzApi.step).toHaveBeenCalledTimes(1);
  });
});
