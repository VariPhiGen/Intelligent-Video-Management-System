import { act, renderHook } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { apiBlob } from '@/lib/api';
import { useSnapshotPreview } from './useSnapshotPreview';

vi.mock('@/lib/api', () => ({ apiBlob: vi.fn() }));
beforeEach(() => {
  vi.useFakeTimers(); vi.clearAllMocks();
  URL.createObjectURL = vi.fn(() => 'blob:preview'); URL.revokeObjectURL = vi.fn();
});

it('debounces hover requests, reuses the five-second cache, and releases images', async () => {
  vi.mocked(apiBlob).mockResolvedValue(new Blob(['jpeg']));
  const { result, rerender, unmount } = renderHook(({ at }) => useSnapshotPreview('gate', at), { initialProps: { at: 101 as number | null } });
  await act(async () => { await vi.advanceTimersByTimeAsync(300); });
  rerender({ at: 106 });
  await act(async () => { await vi.advanceTimersByTimeAsync(300); });
  expect(apiBlob).not.toHaveBeenCalled();
  await act(async () => { await vi.advanceTimersByTimeAsync(300); });
  expect(apiBlob).toHaveBeenCalledOnce(); expect(result.current?.url).toBe('blob:preview');
  rerender({ at: null }); rerender({ at: 108 });
  expect(result.current?.at).toBe(106);
  await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
  expect(apiBlob).toHaveBeenCalledOnce(); unmount(); expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:preview');
});

it('serializes extraction and skips stale queued requests', async () => {
  let finish!: (blob: Blob) => void;
  vi.mocked(apiBlob).mockReturnValueOnce(new Promise(resolve => { finish = resolve; })).mockResolvedValue(new Blob(['next']));
  const { rerender } = renderHook(({ at }) => useSnapshotPreview('gate', at), { initialProps: { at: 100 } });
  await act(async () => { await vi.advanceTimersByTimeAsync(600); });
  rerender({ at: 110 }); await act(async () => { await vi.advanceTimersByTimeAsync(600); });
  rerender({ at: 120 }); await act(async () => { await vi.advanceTimersByTimeAsync(600); });
  expect(apiBlob).toHaveBeenCalledOnce();
  await act(async () => { finish(new Blob(['first'])); await vi.advanceTimersByTimeAsync(0); });
  expect(apiBlob).toHaveBeenCalledTimes(2);
  expect(vi.mocked(apiBlob).mock.calls[1][0]).toContain(encodeURIComponent(new Date(120_000).toISOString()));
});
