import { act, renderHook } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { fetchEvents } from '@/lib/aiEvents';
import { useTimelineMarks } from './timelineMarks';

vi.mock('@/lib/aiEvents', () => ({ fetchEvents: vi.fn() }));

it('reports a failed request as an error and retries the same time window', async () => {
  vi.useFakeTimers();
  vi.mocked(fetchEvents).mockRejectedValueOnce(new Error('Connection interrupted'))
    .mockResolvedValue({ events: [], next_before: null });
  const { result } = renderHook(() => useTimelineMarks('gate', { start: 0, end: 200_000 }, true));
  await act(async () => { await vi.advanceTimersByTimeAsync(350); });
  expect(result.current.status).toBe('error');
  act(() => result.current.retry());
  await act(async () => { await vi.advanceTimersByTimeAsync(350); });
  expect(result.current.status).toBe('ready');
  expect(result.current.marks).toEqual([]);
  expect(fetchEvents).toHaveBeenCalledTimes(2);
});
