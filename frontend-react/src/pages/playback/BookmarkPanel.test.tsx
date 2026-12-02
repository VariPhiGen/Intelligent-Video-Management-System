import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { BookmarkPanel } from './BookmarkPanel';

vi.mock('@/components/Toast', () => ({ useToast: () => vi.fn() }));
const bookmark = { id: 'b1', camera: 'gate', at: 1700000000, title: 'Arrival', note: 'White van', created_at: '2026-11-06T00:00:00Z' };
const data = () => ({ items: [bookmark], loading: false, error: '', truncated: false, reload: vi.fn(), save: vi.fn(async () => {}), remove: vi.fn(async () => {}) });

it('edits a saved bookmark and preserves the original timestamp', async () => {
  const state = data(), onDraft = vi.fn();
  render(<BookmarkPanel data={state} camera="gate" draft={{ at: bookmark.at, bookmark }} onDraft={onDraft} onOpen={vi.fn()} />);
  expect(screen.getByLabelText('Title')).toHaveValue('Arrival');
  expect(screen.getByLabelText('Notes')).toHaveValue('White van');
  fireEvent.change(screen.getByLabelText('Notes'), { target: { value: 'Reviewed and confirmed' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save bookmark' }));
  await waitFor(() => expect(state.save).toHaveBeenCalledWith(bookmark.at, 'Arrival', 'Reviewed and confirmed', 'b1'));
  await waitFor(() => expect(onDraft).toHaveBeenCalledWith(null));
});

it('preserves notes and shows an error when saving fails', async () => {
  const state = data(); state.save.mockRejectedValue(new Error('Server unavailable'));
  render(<BookmarkPanel data={state} camera="gate" draft={{ at: bookmark.at }} onDraft={vi.fn()} onOpen={vi.fn()} />);
  fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Gate incident' } });
  fireEvent.change(screen.getByLabelText('Notes'), { target: { value: 'Keep these notes' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save bookmark' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Server unavailable');
  expect(screen.getByLabelText('Notes')).toHaveValue('Keep these notes');
});

it('opens the bookmarked moment and confirms deletion separately', async () => {
  const state = data(), onOpen = vi.fn();
  render(<BookmarkPanel data={state} camera="gate" draft={null} onDraft={vi.fn()} onOpen={onOpen} />);
  fireEvent.click(screen.getByRole('button', { name: 'Open' }));
  expect(onOpen).toHaveBeenCalledWith(bookmark);
  fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
  expect(state.remove).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Yes, delete' }));
  await waitFor(() => expect(state.remove).toHaveBeenCalledWith('b1'));
});
