import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { mockApi } from '@/test/api';
import type { EventsSummary } from '@/lib/aiEvents';
import { EventSummary } from './EventSummary';

vi.mock('@/lib/auth', () => ({ authHeaders: async () => ({}) }));
const URL = 'GET /api/analytics/events/summary';
const summary: EventsSummary = {
  generated_at: '2026-11-07T10:00:00Z', from: '2026-11-07T08:00:00Z', to: '2026-11-07T10:00:00Z',
  total: 75, camera_count: 2, activity_count: 2, latest_at: '2026-11-07T09:59:00Z', bucket_seconds: 3600,
  buckets: [{ start: '2026-11-07T08:00:00Z', end: '2026-11-07T09:00:00Z', count: 25 },
    { start: '2026-11-07T09:00:00Z', end: '2026-11-07T10:00:00Z', count: 50 }],
  activities: [{ key: 'intrusion', label: 'Intrusion', color: '#f90', count: 50 }, { key: 'fallen', label: 'Person fallen', color: '#f00', count: 25 }],
  cameras: [{ slug: 'gate', name: 'Gate', count: 50 }, { slug: 'yard', name: 'Yard', count: 25 }],
};
const props = { query: {}, paused: false, revision: 0, invalid: false };

it('shows full-filter totals, accessible time buckets, activity bars and a camera table', async () => {
  mockApi({ [URL]: summary });
  render(<EventSummary {...props} />);
  const metric = (await screen.findByText('Matching events')).parentElement!;
  expect(metric).toHaveTextContent('75');
  const chart = screen.getByRole('group', { name: 'Events over time' });
  const bars = within(chart).getAllByRole('button');
  expect(bars).toHaveLength(2);
  expect(screen.getByText(/Each bar is one hour/)).toBeInTheDocument();
  const detail = document.querySelector('.aev-histogram-detail')!;
  expect(detail).toHaveTextContent(/^Busiest hour: .+ with 50 events$/);
  expect(bars[1]).toHaveClass('busiest');
  expect(bars[0]).not.toHaveClass('busiest');
  fireEvent.focus(bars[0]);
  expect(detail).toHaveTextContent(/· 25 events$/);
  fireEvent.focus(bars[1]);
  expect(bars[1]).toHaveAttribute('aria-pressed', 'true');
  expect(detail).toHaveTextContent(/· 50 events · busiest$/);
  expect(screen.queryByText(/bucket|peak/i)).not.toBeInTheDocument();
  fireEvent.click(screen.getByText('Camera breakdown (2)'));
  expect(within(screen.getByRole('table')).getAllByRole('row')).toHaveLength(3);
  expect(screen.getByText('66.7%')).toBeInTheDocument();
});

it('uses the log filters but never its page size or cursor', async () => {
  const path = `${URL}?camera=gate&activity=intrusion&from=2026-11-07T08%3A00%3A00Z&to=2026-11-07T10%3A00%3A00Z`;
  const api = mockApi({ [path]: summary });
  render(<EventSummary {...props} query={{ camera: 'gate', activity: 'intrusion', from: '2026-11-07T08:00:00Z', to: '2026-11-07T10:00:00Z', limit: 50, before: 'cursor' }} />);
  await screen.findByText('Matching events');
  expect(api.called(path)).toBe(true);
  expect(api.calls[0]).not.toContain('limit='); expect(api.calls[0]).not.toContain('before=');
});

it('shows a retryable error instead of implying zero events', async () => {
  const api = mockApi({ [URL]: { status: 503, body: { detail: 'Service unavailable' } } });
  render(<EventSummary {...props} />);
  expect(await screen.findByRole('alert')).toHaveTextContent('Summary unavailable');
  expect(screen.queryByText('Matching events')).not.toBeInTheDocument();
  api.set(URL, summary);
  fireEvent.click(screen.getByRole('button', { name: 'Retry summary' }));
  await screen.findByText('Matching events');
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

it('honors paused updates and explicit refresh without dropping filters', async () => {
  vi.useFakeTimers();
  const api = mockApi({ [URL]: summary });
  const { rerender } = render(<EventSummary {...props} paused />);
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
  expect(api.callCount(URL)).toBe(1);
  rerender(<EventSummary {...props} paused revision={1} />);
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  expect(api.callCount(URL)).toBe(2);
  rerender(<EventSummary {...props} revision={1} />);
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
  expect(api.callCount(URL)).toBe(3);
});

it('does not query an invalid range and handles a valid empty summary', async () => {
  const api = mockApi({ [URL]: { ...summary, total: 0, camera_count: 0, activity_count: 0, latest_at: null, activities: [], cameras: [] } });
  const { rerender } = render(<EventSummary {...props} invalid />);
  expect(api.calls).toHaveLength(0);
  rerender(<EventSummary {...props} />);
  expect(await screen.findByText(/No events match these filters/)).toBeInTheDocument();
  expect(screen.queryByRole('group', { name: 'Events over time' })).not.toBeInTheDocument();
});
