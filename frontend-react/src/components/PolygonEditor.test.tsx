/**
 * PolygonEditor.test.tsx — "Refresh frame" must show a NEW picture.
 *
 * On a PTZ preset the editor draws on the preset's stored reference picture, so re-reading it showed the same image
 * every time and the button looked dead. With onRetake, Refresh first takes a new picture, then reloads; when the
 * camera cannot take one (not at the preset) the reason is shown and the current picture stays.
 */
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const apiBlob = vi.fn(async (_path: string) => new Blob(['jpeg']));
vi.mock('@/lib/api', () => ({ apiBlob: (path: string) => apiBlob(path) }));

import { PolygonEditor } from './PolygonEditor';

class FakeImage {
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  width = 1280;
  height = 720;
  set src(_v: string) { queueMicrotask(() => this.onload?.()); }
}

beforeEach(() => {
  apiBlob.mockClear();
  vi.stubGlobal('Image', FakeImage);
  URL.createObjectURL = vi.fn(() => 'blob:x');
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const flush = () => act(async () => { await new Promise(r => setTimeout(r, 0)); });

async function mount(onRetake?: () => Promise<void>) {
  render(<PolygonEditor cameraId="c1" snapshotPath="/cameras/c1/ptz/presets/3/reference" polygons={[]}
                        drawing={false} onFinish={() => {}} onRetake={onRetake} />);
  await flush();
  expect(apiBlob).toHaveBeenCalledTimes(1);
}

describe('Refresh frame', () => {
  it('re-reads the picture when there is nothing to retake (the live camera snapshot)', async () => {
    await mount();
    fireEvent.click(screen.getByRole('button', { name: /refresh frame/i }));
    await flush();
    expect(apiBlob).toHaveBeenCalledTimes(2);
  });

  it("takes a new picture of the preset first, then shows it", async () => {
    const onRetake = vi.fn(async () => {});
    await mount(onRetake);
    fireEvent.click(screen.getByRole('button', { name: /refresh frame/i }));
    await flush();
    expect(onRetake).toHaveBeenCalledTimes(1);
    expect(apiBlob).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('says why when no new picture could be taken, and keeps the current one', async () => {
    const onRetake = vi.fn(async () => {
      throw new Error('The camera is not at this preset — go to it first, then take the picture');
    });
    await mount(onRetake);
    fireEvent.click(screen.getByRole('button', { name: /refresh frame/i }));
    await flush();
    expect(screen.getByRole('alert').textContent).toMatch(/not at this preset/);
    expect(apiBlob).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: /refresh frame/i })).toBeTruthy();
  });
});
