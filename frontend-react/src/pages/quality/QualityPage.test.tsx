import { beforeEach, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QualityPage } from './QualityPage';
import { ApiError, apiBlob } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import {
  bulkReject, decideReview, exportReviews, getQualityConfig, getReview, listActivityTypes,
  listReviews, skippedText, storageText,
  type QualityConfig, type QualityReview,
} from '@/lib/quality';

vi.mock('@/lib/quality', async (orig) => ({
  ...(await orig<typeof import('@/lib/quality')>()),
  listReviews: vi.fn(), getReview: vi.fn(), decideReview: vi.fn(),
  getQualityConfig: vi.fn(), saveQualityConfig: vi.fn(),
  listActivityTypes: vi.fn(), bulkReject: vi.fn(), exportReviews: vi.fn(),
}));
vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  apiBlob: vi.fn(),
}));
vi.mock('@/lib/auth', () => ({ useAuth: vi.fn() }));
const toast = vi.hoisted(() => vi.fn());
vi.mock('@/components/Toast', () => ({ useToast: () => toast }));

const label: QualityReview = {
  id: 'r1', kind: 'annotation', camera_slug: 'gate-a1b2', label: 'no_helmet',
  occurred_at: '2026-11-12T08:00:00Z', state: 'pending', revision: 3,
  decided_by: null, decided_at: null, reason: null, created_at: '2026-11-12T08:00:01Z',
  box: { x: 0.25, y: 0.5, width: 0.1, height: 0.2 },
  expires_at: '2099-01-01T00:00:00Z', drawn_by: 'op1', event: null,
  publish: { state: 'none' },
};
const aiEvent: QualityReview = {
  ...label, id: 'r2', kind: 'ai_event', label: 'restricted_zone_entry', box: null, drawn_by: null,
  event: { zone: 'Zone 1', confidence: 0.82, object_class: 'person', ended_at: null, source: 'cpu' },
};
const on: QualityConfig = { review_annotations: true, review_ai_events: true, ai_activities: [],
  review_window_minutes: 10080, ai_dedupe_minutes: 10, ai_hourly_cap: 100, evidence_max_mb: 2048 };

beforeEach(() => {
  vi.clearAllMocks();
  URL.createObjectURL = vi.fn(() => 'blob:frame');
  URL.revokeObjectURL = vi.fn();
  vi.mocked(useAuth).mockReturnValue({ isAdmin: true } as any);
  vi.mocked(listReviews).mockResolvedValue({ items: [label, aiEvent], total: 2,
    counts: { pending: 2, approved: 0, rejected: 0 } });
  vi.mocked(getQualityConfig).mockResolvedValue(on);
  vi.mocked(apiBlob).mockResolvedValue(new Blob(['jpeg']));
  vi.mocked(listActivityTypes).mockResolvedValue([
    { key: 'no_helmet', label: 'No helmet', status: 'available' },
    { key: 'restricted_zone_entry', label: 'Restricted zone entry', status: 'available' }]);
});

const renderPage = () => render(<QualityPage />);

it('draws the box as fractions of the frame and approves against the revision on screen', async () => {
  const user = userEvent.setup();
  vi.mocked(decideReview).mockResolvedValue({ ...label, state: 'approved', revision: 4,
    decided_by: 'admin', publish: { state: 'pending', attempts: 0 } });
  renderPage();
  await user.click(await screen.findByText('No helmet'));
  const box = await screen.findByTestId('qr-box');
  expect(box.style.left).toBe('25%');
  expect(box.style.top).toBe('50%');
  expect(box.style.width).toBe('10%');
  await user.type(screen.getByLabelText('Reason (optional)'), 'clear violation');
  await user.click(screen.getByText('Approve'));
  await waitFor(() => expect(decideReview).toHaveBeenCalledWith('r1',
    { decision: 'approve', revision: 3, reason: 'clear violation' }));
  // Decided is not sent: the publish line follows the outbox, not the click.
  expect(await screen.findByText('Queued for the QA destination')).toBeInTheDocument();
});

it('reloads the item on a conflict instead of pretending the decision landed', async () => {
  const user = userEvent.setup();
  vi.mocked(decideReview).mockRejectedValue(new ApiError(409, { error: 'Already approved by sup1.' }, 'Already approved by sup1.'));
  vi.mocked(getReview).mockResolvedValue({ ...label, state: 'approved', revision: 4, decided_by: 'sup1' });
  renderPage();
  await user.click(await screen.findByText('No helmet'));
  await screen.findByTestId('qr-box');
  await user.click(screen.getByText('Approve'));
  await waitFor(() => expect(getReview).toHaveBeenCalledWith('r1'));
  expect(await screen.findByText(/sup1 ·/)).toBeInTheDocument();
  expect(screen.queryByText('Approve')).toBeNull();
});

it("says why a manual label's frame is missing and will not approve it", async () => {
  const user = userEvent.setup();
  vi.mocked(apiBlob).mockRejectedValue(new ApiError(404, 'The stored frame for this label is gone', 'The stored frame for this label is gone'));
  renderPage();
  await user.click(await screen.findByText('No helmet'));
  expect(await screen.findByText('The stored frame for this label is gone')).toBeInTheDocument();
  expect(screen.getByText('Approve')).toBeDisabled();
  expect(screen.getByText('Reject')).toBeEnabled();
});

it('says where a decision went, per destination, and never calls queued "sent"', async () => {
  // Replaces "AI events are not sent anywhere yet": decision outputs
  // (qa-event-review-decision-outputs.md) send them, and the item says how it went.
  const user = userEvent.setup();
  const line = (destination: string, state: string, extra: Record<string, unknown> = {}) => ({
    destination_id: destination, destination, kind: 'webhook', state, attempts: 0, last_error: null, text: state, ...extra });
  vi.mocked(listReviews).mockResolvedValue({ items: [{ ...aiEvent, state: 'approved', decided_by: 'sup1',
    decided_at: '2026-11-12T09:00:00Z', outputs: [
      line('Plant Kafka', 'sent', { kind: 'kafka' }),
      line('Alarm API', 'retrying', { attempts: 2, last_error: 'Receiver returned HTTP 503' }),
      line('Old hook', 'failed', { last_error: 'Not sent: the destination was off or removed' })] }],
    total: 1, counts: { pending: 0, approved: 1, rejected: 0 } });
  renderPage();
  await user.click(await screen.findByText('Restricted zone entry'));
  const list = await screen.findByRole('list', { name: 'Where this decision was sent' });
  expect(list.textContent).toContain('Sent to Plant Kafka');
  expect(list.textContent).toContain('Queued for Alarm API · 2 attempts · last error: Receiver returned HTTP 503');
  expect(list.textContent).toContain('Failed: Old hook · Not sent: the destination was off or removed');
  expect(screen.getByText('The detector did not report a box for this event.')).toBeInTheDocument();
});

it('says when a decision was sent nowhere, and why when the settings could not send it', async () => {
  const user = userEvent.setup();
  vi.mocked(listReviews).mockResolvedValue({ items: [
    { ...aiEvent, state: 'approved', decided_by: 'sup1', decided_at: '2026-11-12T09:00:00Z', outputs: [] },
    { ...label, state: 'rejected', decided_by: 'sup1', decided_at: '2026-11-12T09:00:00Z', outputs: [],
      output_note: 'No Label Studio project for this label' }],
    total: 2, counts: { pending: 0, approved: 1, rejected: 1 } });
  renderPage();
  await user.click(await screen.findByText('Restricted zone entry'));
  expect(await screen.findByText(/This decision was not sent anywhere/)).toBeInTheDocument();
  await user.click(screen.getByText('No helmet'));
  expect(await screen.findByText('No Label Studio project for this label')).toBeInTheDocument();
});

it('says the page is off instead of showing an empty queue, and points an admin at its settings', async () => {
  vi.mocked(getQualityConfig).mockResolvedValue({ ...on, review_annotations: false, review_ai_events: false });
  vi.mocked(listReviews).mockResolvedValue({ items: [], total: 0, counts: { pending: 0, approved: 0, rejected: 0 } });
  renderPage();
  expect(await screen.findByText(/Nothing is sent to this page yet/)).toBeInTheDocument();
  expect(screen.getByRole('link', { name: 'Administration → Quality review' }))
    .toHaveAttribute('href', '#/admin?tab=quality');
  // The settings themselves live under Administration now, not in a dialog here.
  expect(screen.getByRole('link', { name: 'Settings' })).toHaveAttribute('href', '#/admin?tab=quality');
  expect(screen.queryByText('Send AI events here')).toBeNull();
});

it('shows the volume guard and storage notes on one line', async () => {
  const mb = 1024 ** 2;
  vi.mocked(listReviews).mockResolvedValue({ items: [], total: 0,
    counts: { pending: 0, approved: 0, rejected: 0 },
    skipped: { hours: 24, repeat: 3, over_cap: 0 },
    storage: { used_bytes: 300 * mb, max_bytes: 2048 * mb, frames: 1200, object_store: true } });
  renderPage();
  const skipped = await screen.findByTestId('qr-skipped');
  expect(screen.getByTestId('qr-storage').parentElement).toBe(skipped.parentElement);
});

it('clears the type filter with the others', async () => {
  const user = userEvent.setup();
  renderPage();
  await screen.findByText('No helmet', { selector: '.qr-row-label' });
  await user.selectOptions(screen.getByLabelText('Show'), 'ai_event');
  await user.click(screen.getByText('Clear filters'));
  expect(screen.getByLabelText('Show')).toHaveValue('');
  await waitFor(() => expect(listReviews).toHaveBeenLastCalledWith(
    expect.not.objectContaining({ kind: expect.anything() })));
});

it('hides Settings from a reviewer who is not an admin', async () => {
  vi.mocked(useAuth).mockReturnValue({ isAdmin: false } as any);
  renderPage();
  await screen.findByText('No helmet');
  expect(screen.queryByText('Settings')).toBeNull();
});

it('decides with A and R, moves with J and K, and ignores letters typed as a reason', async () => {
  const user = userEvent.setup();
  vi.mocked(decideReview).mockResolvedValue({ ...label, state: 'approved', revision: 4 });
  renderPage();
  await screen.findByText('No helmet');
  await user.keyboard('j');                               // first item
  await screen.findByTestId('qr-box');
  await user.type(screen.getByLabelText('Reason (optional)'), 'a reason');
  expect(decideReview).not.toHaveBeenCalled();             // typing is not deciding
  screen.getByLabelText('Reason (optional)').blur();
  await user.keyboard('a');
  await waitFor(() => expect(decideReview).toHaveBeenCalledWith('r1',
    { decision: 'approve', revision: 3, reason: 'a reason' }));
});

it('moves to the next item with J', async () => {
  const user = userEvent.setup();
  renderPage();
  await screen.findByText('No helmet');
  await user.keyboard('jj');
  expect(await screen.findByText('Restricted zone entry', { selector: '.qr-detail-title' })).toBeInTheDocument();
  await user.keyboard('k');
  expect(await screen.findByText('No helmet', { selector: '.qr-detail-title' })).toBeInTheDocument();
});

it('bulk rejects with each revision and reports the items it left alone', async () => {
  const user = userEvent.setup();
  vi.spyOn(window, 'confirm').mockReturnValue(true);
  vi.mocked(bulkReject).mockResolvedValue({ rejected: ['r1'], conflicts: ['r2'], missing: [] });
  renderPage();
  await screen.findByText('No helmet');
  await user.click(screen.getByLabelText('Select every item on this page'));
  await user.click(screen.getByText('Reject selected (2)'));
  await waitFor(() => expect(bulkReject).toHaveBeenCalledWith(
    [{ id: 'r1', revision: 3 }, { id: 'r2', revision: 3 }]));
  await waitFor(() => expect(toast).toHaveBeenCalledWith(
    'Rejected 1. 1 changed or were decided by someone else and were left alone.', 'err'));
});

it('offers no bulk approve', async () => {
  const user = userEvent.setup();
  renderPage();
  await screen.findByText('No helmet');
  await user.click(screen.getByLabelText('Select every item on this page'));
  expect(screen.queryByText(/Approve selected/)).toBeNull();
});

it('says how many AI events the volume guard did not queue', async () => {
  vi.mocked(listReviews).mockResolvedValue({ items: [], total: 0,
    counts: { pending: 0, approved: 0, rejected: 0 },
    skipped: { hours: 24, repeat: 3, over_cap: 40 } });
  renderPage();
  expect(await screen.findByTestId('qr-skipped')).toHaveTextContent(
    '43 more AI events were not queued in the last 24 h: 3 repeats of an object already queued, 40 over the hourly limit.');
});

it('writes nothing about skipped events when none were', () => {
  expect(skippedText({ hours: 24, repeat: 0, over_cap: 0 })).toBeNull();
  expect(skippedText(undefined)).toBeNull();
});

it('filters by camera and sends the same filters to the export', async () => {
  const user = userEvent.setup();
  vi.mocked(listReviews).mockResolvedValue({ items: [label], total: 1,
    counts: { pending: 1, approved: 0, rejected: 0 },
    facets: { cameras: ['gate-a1b2', 'yard-9z'], labels: ['no_helmet'] } });
  renderPage();
  await screen.findByText('No helmet', { selector: '.qr-row-label' });
  await user.selectOptions(screen.getByLabelText('Camera'), 'yard-9z');
  await waitFor(() => expect(listReviews).toHaveBeenLastCalledWith(
    expect.objectContaining({ camera: 'yard-9z', state: 'pending' })));
  await user.click(screen.getByText('Export CSV'));
  expect(exportReviews).toHaveBeenCalledWith({ state: 'pending', camera: 'yard-9z' });
});

it('shows Export only to someone granted it', async () => {
  vi.mocked(useAuth).mockReturnValue({ isAdmin: false, me: { permissions: { qa_review: true } } } as any);
  renderPage();
  await screen.findByText('No helmet');
  expect(screen.queryByText('Export CSV')).toBeNull();
});

it('says whether an AI event\'s frame is kept with the review', async () => {
  const user = userEvent.setup();
  vi.mocked(listReviews).mockResolvedValue({ items: [{ ...aiEvent, frame_stored: true }], total: 1,
    counts: { pending: 1, approved: 0, rejected: 0 } });
  renderPage();
  await user.click(await screen.findByText('Restricted zone entry'));
  expect(await screen.findByText('Kept with this review.')).toBeInTheDocument();
});

it('says what the kept frames weigh, and warns near the limit', async () => {
  const mb = 1024 ** 2;
  expect(storageText(undefined)).toBeNull();
  expect(storageText({ used_bytes: 0, max_bytes: 2048 * mb, frames: 0, object_store: true })).toBeNull();
  expect(storageText({ used_bytes: 300 * mb, max_bytes: 2048 * mb, frames: 1200, object_store: true }))
    .toBe('Kept AI-event frames: 300 MB of 2.0 GB (1,200 frames)');
  expect(storageText({ used_bytes: 1900 * mb, max_bytes: 2048 * mb, frames: 8000, object_store: true }))
    .toMatch(/Near the limit: the oldest decided frames are removed first\.$/);
  vi.mocked(listReviews).mockResolvedValue({ items: [label], total: 1,
    counts: { pending: 1, approved: 0, rejected: 0 },
    storage: { used_bytes: 300 * mb, max_bytes: 2048 * mb, frames: 1200, object_store: true } });
  renderPage();
  expect(await screen.findByTestId('qr-storage')).toHaveTextContent('300 MB of 2.0 GB');
});
