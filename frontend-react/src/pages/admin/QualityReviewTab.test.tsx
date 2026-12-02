/**
 * Administration → Quality review: the settings that used to be a dialog on
 * the Quality page. The activity checklist is what cameras are configured with
 * (not the CPU engine's catalog), a saved key no camera has any more stays
 * ticked and marked, and numbers are clamped at save.
 */
import { beforeEach, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QualityReviewTab } from './QualityReviewTab';
import { getQualityConfig, listConfiguredActivities, saveQualityConfig, type QualityConfig } from '@/lib/quality';
import { listDestinations, saveDestination, type Destination } from '@/lib/eventIntegrations';
import { getQaSink } from '@/lib/qaSink';

vi.mock('@/lib/quality', async (orig) => ({
  ...(await orig<typeof import('@/lib/quality')>()),
  getQualityConfig: vi.fn(), saveQualityConfig: vi.fn(), listConfiguredActivities: vi.fn(),
}));
const toast = vi.hoisted(() => vi.fn());
vi.mock('@/components/Toast', () => ({ useToast: () => toast }));
vi.mock('@/lib/eventIntegrations', () => ({ listDestinations: vi.fn(), saveDestination: vi.fn() }));
vi.mock('@/lib/qaSink', () => ({ getQaSink: vi.fn() }));
// The legacy feed's own form has its own suite (QaSinkTab.test.tsx).
vi.mock('./QaSinkTab', () => ({ QaSinkTab: () => <form aria-label="QA sink form" /> }));

const on: QualityConfig = { review_annotations: true, review_ai_events: true, ai_activities: [],
  review_window_minutes: 10080, ai_dedupe_minutes: 10, ai_hourly_cap: 100, evidence_max_mb: 2048 };

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(getQualityConfig).mockResolvedValue(on);
  // As cameras configure them: a catalog type with its label, and a
  // DeepStream activity the catalog does not have.
  vi.mocked(listConfiguredActivities).mockResolvedValue([
    { key: 'restricted_zone_entry', label: 'Restricted zone entry', cameras: 2 },
    { key: 'unauthorised_access', label: null, cameras: 3 }]);
  vi.mocked(saveQualityConfig).mockImplementation(async c => c);
  vi.mocked(listDestinations).mockResolvedValue([hook, kafka, studio, email]);
  vi.mocked(getQaSink).mockResolvedValue({ enabled: true } as any);
});

const dest = (id: string, name: string, kind: Destination['kind'], over: Partial<Destination> = {}): Destination => ({
  id, name, kind, config: kind === 'labelstudio' ? { url: 'https://ls.site.lan', default_project: 3, projects: {} } : {},
  enabled: true, media: false, allow_insecure: false, rate_per_min: 60, max_age_s: null, has_secret: true,
  last_success_at: null, last_error_at: null, last_error: null, ...over });
const hook = dest('d-hook', 'Alarm API', 'webhook');
const kafka = dest('d-kafka', 'Plant Kafka', 'kafka', { enabled: false });
const studio = dest('d-ls', 'False positives', 'labelstudio');
const email = dest('d-mail', 'Ops email', 'email');

it('offers the activities cameras are configured with, and saves the ticked ones and the limits', async () => {
  const user = userEvent.setup();
  vi.mocked(getQualityConfig).mockResolvedValue({ ...on, review_annotations: false, review_ai_events: false });
  render(<QualityReviewTab />);
  await user.click(await screen.findByRole('switch', { name: /AI events/ }));
  // A DeepStream activity the catalog lacks is offered, readably, with its camera count.
  await user.click(await screen.findByRole('checkbox', { name: /Unauthorised access · 3 cameras/ }));
  expect(screen.getByRole('checkbox', { name: /Restricted zone entry · 2 cameras/ })).not.toBeChecked();
  expect(screen.queryByPlaceholderText(/people_gathering/)).toBeNull();     // no free-text keys
  const cap = screen.getByLabelText(/At most, per activity/);
  await user.clear(cap);
  await user.type(cap, '25');
  const kept = screen.getByLabelText(/Keep AI-event frames up to/);
  await user.clear(kept);
  await user.type(kept, '5000');
  await user.click(screen.getByRole('button', { name: 'Save quality settings' }));
  await waitFor(() => expect(saveQualityConfig).toHaveBeenCalledWith(expect.objectContaining({
    review_annotations: false, review_ai_events: true, ai_activities: ['unauthorised_access'],
    ai_hourly_cap: 25, ai_dedupe_minutes: 10, evidence_max_mb: 5000,
  })));
  expect(toast).toHaveBeenCalledWith('Quality settings saved', 'ok');
});

it('keeps a saved activity no camera has any more, ticked and marked', async () => {
  vi.mocked(getQualityConfig).mockResolvedValue({ ...on, ai_activities: ['unauthorised_access', 'stray_parking'] });
  render(<QualityReviewTab />);
  expect(await screen.findByRole('checkbox', { name: /Unauthorised access/ })).toBeChecked();
  expect(screen.getByRole('checkbox', { name: /Stray parking · not on any camera now/ })).toBeChecked();
});

it('says when no camera has any activity yet', async () => {
  vi.mocked(listConfiguredActivities).mockResolvedValue([]);
  render(<QualityReviewTab />);
  expect(await screen.findByText(/No activity is configured on any camera yet/)).toBeInTheDocument();
});

it('clamps the limits at save, not per keystroke', async () => {
  const user = userEvent.setup();
  render(<QualityReviewTab />);
  const cap = await screen.findByLabelText(/At most, per activity/);
  await user.clear(cap);
  await user.click(screen.getByRole('button', { name: 'Save quality settings' }));
  await waitFor(() => expect(saveQualityConfig).toHaveBeenCalledWith(expect.objectContaining({ ai_hourly_cap: 1 })));
});

it('says so when the settings cannot be loaded', async () => {
  vi.mocked(getQualityConfig).mockRejectedValue(new Error('forbidden'));
  render(<QualityReviewTab />);
  expect(await screen.findByText('forbidden')).toBeInTheDocument();
});


// ── When a reviewer decides (qa-event-review-decision-outputs.md, criterion 7) ──

it('shows Approved and Rejected and saves the destinations with their format and kinds', async () => {
  const user = userEvent.setup();
  vi.mocked(getQualityConfig).mockResolvedValue({ ...on,
    on_approve: [{ destination_id: 'd-hook', format: 'vms', kinds: ['annotation', 'ai_event'] }],
    on_reject: { enabled: false, destination_id: null, kinds: ['annotation', 'ai_event'] } });
  render(<QualityReviewTab />);
  const approved = await screen.findByRole('group', { name: 'Approved' });
  // The destination list loads after the settings: wait for it, not for the group.
  await waitFor(() => expect(approved.textContent).toContain('Alarm API'));
  // Only Kafka and webhook destinations can take an approval; the email one is not offered.
  const add = screen.getByLabelText('Add an approval destination');
  expect([...add.querySelectorAll('option')].map(o => o.textContent)).toEqual(
    ['Add an existing destination…', 'Plant Kafka (Kafka)']);
  await user.selectOptions(add, 'd-kafka');
  // A destination that is off says so where it is chosen.
  expect(approved.textContent).toContain('Off: nothing is sent until it is turned on.');
  await user.selectOptions(screen.getByLabelText('Message format for Plant Kafka'), 'qa_event_updated');
  await user.click(screen.getByRole('group', { name: 'Kinds sent to Plant Kafka' }).querySelectorAll('input')[1]);
  await user.click(screen.getByRole('switch', { name: /Send rejected items to Label Studio/ }));
  await user.selectOptions(screen.getByLabelText('Label Studio destination'), 'd-ls');
  await user.click(screen.getByRole('button', { name: 'Save quality settings' }));
  await waitFor(() => expect(saveQualityConfig).toHaveBeenCalledWith(expect.objectContaining({
    on_approve: [{ destination_id: 'd-hook', format: 'vms', kinds: ['annotation', 'ai_event'] },
                 { destination_id: 'd-kafka', format: 'qa_event_updated', kinds: ['annotation'] }],
    on_reject: { enabled: true, destination_id: 'd-ls', kinds: ['annotation', 'ai_event'] },
  })));
});

it('adds a new destination in place and lists it under Approved', async () => {
  const user = userEvent.setup();
  const created = dest('d-new', 'Plant hook', 'webhook', { enabled: false });
  vi.mocked(saveDestination).mockResolvedValue(created);
  render(<QualityReviewTab />);
  await user.click(await screen.findByRole('button', { name: 'New destination…' }));
  // The Event integrations form, offering only what an approval can go to.
  const kinds = screen.getByRole('radiogroup', { name: 'Delivery method' });
  expect([...kinds.querySelectorAll('[role=radio]')].map(r => r.querySelector('b')?.textContent)).toEqual(['Webhook', 'Kafka']);
  await user.click(screen.getByText('Webhook'));
  await user.type(screen.getByLabelText('Destination name'), 'Plant hook');
  await user.type(screen.getByLabelText('Webhook URL'), 'https://hooks.site.lan/qa');
  await user.click(screen.getByRole('button', { name: 'Save destination' }));
  await waitFor(() => expect(saveDestination).toHaveBeenCalledWith(null, expect.objectContaining({
    name: 'Plant hook', kind: 'webhook', config: expect.objectContaining({ url: 'https://hooks.site.lan/qa' }) })));
  expect(await screen.findByLabelText('Message format for Plant hook')).toHaveValue('vms');
});

it('maps labels to Label Studio projects when adding one', async () => {
  const user = userEvent.setup();
  vi.mocked(saveDestination).mockResolvedValue(dest('d-ls2', 'Site LS', 'labelstudio'));
  render(<QualityReviewTab />);
  await user.click(await screen.findByRole('switch', { name: /Send rejected items to Label Studio/ }));
  await user.click(screen.getByRole('button', { name: 'New Label Studio…' }));
  expect(screen.queryByRole('radiogroup', { name: 'Delivery method' })).toBeNull();
  await user.type(screen.getByLabelText('Destination name'), 'Site LS');
  await user.type(screen.getByLabelText('Label Studio URL'), 'https://ls.site.lan');
  await user.type(screen.getByLabelText('Default project ID'), '3');
  await user.click(screen.getByRole('button', { name: 'Add a label' }));
  await user.type(screen.getByLabelText('Label 1'), 'unauthorised_access');
  await user.type(screen.getByLabelText('Project for label 1'), '7');
  await user.click(screen.getByRole('button', { name: 'Add a label' }));     // left blank: not a mapping
  await user.type(screen.getByLabelText('Destination secret'), 'token-1');
  await user.click(screen.getByRole('button', { name: 'Save destination' }));
  await waitFor(() => expect(saveDestination).toHaveBeenCalledWith(null, expect.objectContaining({
    kind: 'labelstudio', secret: 'token-1',
    config: expect.objectContaining({ url: 'https://ls.site.lan', default_project: 3,
                                      projects: { unauthorised_access: 7 } }) })));
  expect(await screen.findByRole('group', { name: 'Kinds sent to Label Studio' })).toBeInTheDocument();
});

it('refuses to save rejections switched on with no Label Studio chosen', async () => {
  const user = userEvent.setup();
  render(<QualityReviewTab />);
  await user.click(await screen.findByRole('switch', { name: /Send rejected items to Label Studio/ }));
  await user.click(screen.getByRole('button', { name: 'Save quality settings' }));
  expect(toast).toHaveBeenCalledWith('Choose a Label Studio destination for rejections, or turn that off', 'err');
  expect(saveQualityConfig).not.toHaveBeenCalled();
});

it('keeps the QA app legacy feed and its form under Approved', async () => {
  render(<QualityReviewTab />);
  const approved = await screen.findByRole('group', { name: 'Approved' });
  expect(approved.textContent).toContain('QA app — legacy label feed');
  // Says whether it is on, and its own form opens from here, not a link away.
  await waitFor(() => expect(approved.querySelector('.qr-legacy .qrd-pill')?.textContent).toBe('On'));
  expect(screen.queryByRole('form', { name: 'QA sink form' })).toBeNull();
  await userEvent.setup().click(screen.getByRole('button', { name: 'Configure' }));
  expect(screen.getByRole('form', { name: 'QA sink form' })).toBeInTheDocument();
});

it('turns an off destination on from here', async () => {
  const user = userEvent.setup();
  vi.mocked(getQualityConfig).mockResolvedValue({ ...on,
    on_approve: [{ destination_id: 'd-kafka', format: 'vms', kinds: ['annotation'] }] });
  vi.mocked(saveDestination).mockResolvedValue({ ...kafka, enabled: true });
  render(<QualityReviewTab />);
  await user.click(await screen.findByRole('button', { name: 'Turn on' }));
  expect(saveDestination).toHaveBeenCalledWith('d-kafka', { enabled: true });
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Turn on' })).toBeNull());
});
