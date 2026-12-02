import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { mockApi } from '@/test/api';
import { aiEvent } from '@/test/aiEvents';
import { CameraEventsView, VIEW_POLL_MS } from './CameraEventsView';

vi.mock('./EventSummary', () => ({ EventSummary: () => null }));

vi.mock('@/lib/auth', () => ({ authHeaders: async () => ({}) }));
const event = aiEvent('new', '2026-11-06T05:00:00Z');
const older = aiEvent('old', '2026-11-05T05:00:00Z');
const url = 'GET /api/analytics/events?limit=50';
const props = { canPlayback: true, onOpenPlayback: vi.fn() };

/** Pick a November-2026 day in the From / To calendar, then type a time. */
function pickDateTime(label: 'From' | 'To', day: number, time?: string) {
  fireEvent.click(screen.getByRole('button', { name: `${label} date` }));
  fireEvent.click(screen.getByRole('button', { name: new Date(2026, 10, day).toLocaleDateString() }));
  if (time) fireEvent.change(screen.getByLabelText(`${label} time`), { target: { value: time } });
}

it('includes historical camera choices and applies camera filters on the server', async () => {
  const cameraUrl = `GET /api/analytics/events?camera=${event.camera.slug}&limit=50`;
  const api = mockApi({ [url]: { events: [event], next_before: null }, [cameraUrl]: { events: [event], next_before: null } });
  render(<CameraEventsView {...props} />);
  await waitFor(() => expect(screen.getByRole('combobox', { name: 'Camera' }).querySelectorAll('option')).toHaveLength(2));
  fireEvent.change(screen.getByRole('combobox', { name: 'Camera' }), { target: { value: event.camera.slug } });
  await waitFor(() => expect(api.called(cameraUrl)).toBe(true));
  expect(screen.getByRole('combobox', { name: 'Camera' })).toHaveValue(event.camera.slug);
  expect(screen.getByRole('combobox', { name: 'Activity' })).toHaveTextContent(event.activity.label);
});

it('distinguishes a failed request from a quiet camera and supports manual retry', async () => {
  const api = mockApi({ [url]: { status: 503, body: { detail: 'Events service unavailable' } } });
  render(<CameraEventsView {...props} />);
  expect(await screen.findByRole('alert')).toHaveTextContent('Events service unavailable');
  expect(screen.queryByText('No events recorded')).not.toBeInTheDocument();
  api.set(url, { events: [event], next_before: 'cursor' });
  fireEvent.click(screen.getByRole('button', { name: 'Refresh events' }));
  expect(await screen.findByRole('button', { name: 'Load older events' })).toBeInTheDocument();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

it('pauses automatic insertion when loading history and resumes only when requested', async () => {
  vi.useFakeTimers();
  const olderUrl = 'GET /api/analytics/events?before=cursor&limit=50';
  const api = mockApi({ [url]: { events: [event], next_before: 'cursor' }, [olderUrl]: { events: [older], next_before: null } });
  const { container } = render(<CameraEventsView {...props} />);
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  fireEvent.click(screen.getByRole('button', { name: 'Load older events' }));
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  expect(container.querySelectorAll('[data-event-id]')).toHaveLength(2);
  expect(screen.getByRole('status')).toHaveTextContent('Updates paused');
  await act(async () => { await vi.advanceTimersByTimeAsync(VIEW_POLL_MS * 2); });
  expect(api.callCount(url)).toBe(1);
  fireEvent.click(screen.getByRole('button', { name: 'Resume updates' }));
  await act(async () => { await vi.advanceTimersByTimeAsync(VIEW_POLL_MS); });
  expect(api.callCount(url)).toBe(2);
  expect(container.querySelectorAll('[data-event-id]')).toHaveLength(2);
});

it('discards an in-flight response when the date range becomes invalid', async () => {
  vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(new Date(2026, 10, 7, 12, 0));
  mockApi({ [url]: { events: [], next_before: null } });
  const originalFetch = globalThis.fetch;
  let finish: ((response: Response) => void) | undefined;
  globalThis.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) =>
    String(input).includes('from=') ? new Promise<Response>(resolve => { finish = resolve; }) : originalFetch(input, init));
  render(<CameraEventsView {...props} />);
  await screen.findByText('No events recorded');
  pickDateTime('From', 6, '09:00');
  await waitFor(() => expect(finish).toBeDefined());
  pickDateTime('To', 6, '08:00');
  await act(async () => { finish!(new Response(JSON.stringify({ events: [event], next_before: null }), { headers: { 'Content-Type': 'application/json' } })); });
  expect(screen.getByRole('alert')).toHaveTextContent('"From" is after "To"');
  expect(screen.getByText(/0 loaded/)).toBeInTheDocument();
  globalThis.fetch = originalFetch; vi.useRealTimers();
});

it('cannot pick a future day, rejects a future time, and applies a day as soon as it is picked', async () => {
  vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(new Date(2026, 10, 7, 12, 0));
  const api = mockApi({ [url]: { events: [], next_before: null } });
  render(<CameraEventsView {...props} />);
  await screen.findByText('No events recorded');
  fireEvent.click(screen.getByRole('button', { name: 'From date' }));
  expect(screen.getByRole('button', { name: `${new Date(2026, 10, 8).toLocaleDateString()}, in the future` })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: new Date(2026, 10, 7).toLocaleDateString() }));
  const fromIso = encodeURIComponent(new Date(2026, 10, 7, 0, 0).toISOString());
  await waitFor(() => expect(api.calls.some(c => c.includes(`from=${fromIso}`))).toBe(true));
  fireEvent.change(screen.getByLabelText('From time'), { target: { value: '18:00' } });
  expect(screen.getByRole('alert')).toHaveTextContent('"From" is in the future');
  vi.useRealTimers();
});

it('a quick range filters immediately and leaves "To" open', async () => {
  const api = mockApi({ [url]: { events: [], next_before: null } });
  render(<CameraEventsView {...props} />);
  await screen.findByText('No events recorded');
  fireEvent.click(screen.getByRole('button', { name: 'Last 24 hours' }));
  await waitFor(() => expect(api.calls.some(c => c.includes('from=') && !c.includes('to='))).toBe(true));
  expect(screen.queryByText(/Fixed time range/)).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Pause updates' })).toBeInTheDocument();   // still live
});
