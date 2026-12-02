/**
 * quality.ts — the Quality page's API: manual labels and AI events waiting for
 * a human decision.
 *
 * Every route is gated on `qa_review` server-side, the frame included; the
 * switches are admin-only to change. The frame is behind the bearer token, so
 * it is fetched with AuthImg, never a plain <img src>.
 */
import { apiDownload, apiFetch } from '@/lib/api';

export type ReviewState = 'pending' | 'approved' | 'rejected';
export type ReviewKind = 'annotation' | 'ai_event';

/** A box as fractions of the frame, top-left origin. */
export interface NormBox { x: number; y: number; width: number; height: number }

/** What happened after the decision. Never "sent" until the outbox says so. */
export interface PublishState {
  state: 'none' | 'no_destination' | 'not_published' | 'pending' | 'sent' | 'failed' | string;
  detail?: string;
  attempts?: number;
  last_error?: string | null;
  sent_at?: string | null;
}

/** Where one decision was sent, and how that went (services/quality/quality_outputs.py). */
export interface OutputLine {
  destination_id: string;
  destination: string;
  kind: string;
  format?: string | null;
  project?: number | null;
  state: 'pending' | 'sending' | 'retrying' | 'sent' | 'failed' | 'expired' | 'suppressed' | string;
  attempts: number;
  last_error: string | null;
  sent_at?: string | null;
  provider_ref?: string | null;
  text: string;
}

export interface QualityReview {
  id: string;
  kind: ReviewKind;
  camera_slug: string;
  /** The class key of a manual label, or the activity key of an AI event. */
  label: string;
  occurred_at: string;
  state: ReviewState;
  revision: number;
  decided_by: string | null;
  decided_at: string | null;
  reason: string | null;
  created_at: string | null;
  box: NormBox | null;
  expires_at: string | null;
  drawn_by: string | null;
  event: { zone: string | null; confidence: number | null; object_class: string | null;
           ended_at: string | null; source: string | null } | null;
  publish: PublishState;
  /** AI events: true once the frame is kept with the review. Null for labels. */
  frame_stored?: boolean | null;
  /** Per destination, what the decision sent. Empty until decided, or when nothing is set. */
  outputs?: OutputLine[];
  /** Why the decision sent nothing where the settings say it would. */
  output_note?: string | null;
}

/** AI events the volume guard did not queue, over the last `hours`. */
export interface SkippedSummary { hours: number; repeat: number; over_cap: number }

/** What the kept AI-event frames weigh against their limit. */
export interface StorageUsage { used_bytes: number; max_bytes: number; frames: number; object_store: boolean }

export interface ReviewPage {
  items: QualityReview[];
  total: number;
  counts: Record<ReviewState, number>;
  /** Every camera and label in the queue, for the filter dropdowns. */
  facets?: { cameras: string[]; labels: string[] };
  skipped?: SkippedSummary;
  storage?: StorageUsage;
}

export interface QualityConfig {
  review_annotations: boolean;
  review_ai_events: boolean;
  /** Empty = every activity. */
  ai_activities: string[];
  review_window_minutes: number;
  /** An object already queued within this many minutes is not queued again. 0 = off. */
  ai_dedupe_minutes: number;
  /** At most this many AI events per activity per hour. */
  ai_hourly_cap: number;
  /** MiB of kept AI-event frames in total; the oldest go first past it. */
  evidence_max_mb: number;
  /** Administration → Quality review → "When a reviewer decides". */
  on_approve?: ApproveOutput[];
  on_reject?: RejectOutput;
  storage?: StorageUsage;
  updated_by?: string | null;
  updated_at?: string | null;
}

export const listReviews = (params: Record<string, string> = {}) => {
  const q = new URLSearchParams(params).toString();
  return apiFetch<ReviewPage>(`/quality/reviews${q ? `?${q}` : ''}`);
};

export const getReview = (id: string) =>
  apiFetch<QualityReview>(`/quality/reviews/${encodeURIComponent(id)}`);

export const decideReview = (
  id: string, body: { decision: 'approve' | 'reject'; revision: number; reason?: string },
) =>
  apiFetch<QualityReview>(`/quality/reviews/${encodeURIComponent(id)}/decision`, {
    method: 'POST', body: JSON.stringify(body),
  });

/** Path for AuthImg, which prefixes /api itself. */
export const reviewImagePath = (id: string) =>
  `/quality/reviews/${encodeURIComponent(id)}/image`;

/** An approval's destination: a Kafka or webhook destination of Event integrations. */
export interface ApproveOutput {
  destination_id: string;
  format: 'vms' | 'qa_event_updated';
  kinds: ReviewKind[];
}

/** A rejection's destination: one Label Studio, as a false-positive sample. */
export interface RejectOutput {
  enabled: boolean;
  destination_id: string | null;
  kinds: ReviewKind[];
}

export const getQualityConfig = () => apiFetch<QualityConfig>('/quality/config');

export const saveQualityConfig = (body: QualityConfig) =>
  apiFetch<QualityConfig>('/quality/config', {
    method: 'PUT',
    body: JSON.stringify({
      review_annotations: body.review_annotations,
      review_ai_events: body.review_ai_events,
      ai_activities: body.ai_activities,
      review_window_minutes: body.review_window_minutes,
      ai_dedupe_minutes: body.ai_dedupe_minutes,
      ai_hourly_cap: body.ai_hourly_cap,
      evidence_max_mb: body.evidence_max_mb,
      // Omitted when unknown, so an older page cannot wipe them.
      ...(body.on_approve ? { on_approve: body.on_approve } : {}),
      ...(body.on_reject ? { on_reject: body.on_reject } : {}),
    }),
  });

/** Reject several items; each names the revision the reviewer saw. */
export const bulkReject = (items: { id: string; revision: number }[], reason?: string) =>
  apiFetch<{ rejected: string[]; conflicts: string[]; missing: string[] }>(
    '/quality/reviews/bulk-reject', {
      method: 'POST', body: JSON.stringify({ items, reason: reason || undefined }),
    });

/** Download the decisions as CSV with the current filters (qa_review_export). */
export const exportReviews = (params: Record<string, string>) => {
  const q = new URLSearchParams(params).toString();
  return apiDownload(`/quality/reviews/export.csv${q ? `?${q}` : ''}`, 'quality-reviews.csv');
};

/** The activity catalog, for the Settings checklist. */
/** An activity type configured on at least one camera or PTZ preset, and on
 *  how many cameras. `label` is the catalog's where it has one. */
export interface ConfiguredActivity { key: string; label: string | null; cameras: number }

/** What the settings' "only these activities" checklist offers: what cameras
 *  are configured with, not the CPU engine's catalog (DeepStream activities
 *  are configured on cameras but are not in it). Admin only. */
export const listConfiguredActivities = () =>
  apiFetch<ConfiguredActivity[]>('/quality/activities');

export const listActivityTypes = () =>
  apiFetch<{ key: string; label: string; status: string }[]>('/cameras/analytics/types');

/** "Kept frames: 1.2 GB of 2.0 GB (4,812 frames)", or null with no frames. */
export function storageText(s: StorageUsage | undefined): string | null {
  if (!s || !s.frames) return null;
  const gb = (n: number) => (n >= 1024 ** 3 ? `${(n / 1024 ** 3).toFixed(1)} GB` : `${Math.round(n / 1024 ** 2)} MB`);
  const full = s.max_bytes > 0 && s.used_bytes >= s.max_bytes * 0.9;
  return `Kept AI-event frames: ${gb(s.used_bytes)} of ${gb(s.max_bytes)} (${s.frames.toLocaleString()} frame${s.frames === 1 ? '' : 's'})`
    + (full ? '. Near the limit: the oldest decided frames are removed first.' : '');
}

/** "N more AI events were not queued…", or null when nothing was turned away. */
export function skippedText(s: SkippedSummary | undefined): string | null {
  if (!s) return null;
  const total = s.repeat + s.over_cap;
  if (!total) return null;
  const parts: string[] = [];
  if (s.repeat) parts.push(`${s.repeat} repeat${s.repeat === 1 ? '' : 's'} of an object already queued`);
  if (s.over_cap) parts.push(`${s.over_cap} over the hourly limit`);
  return `${total} more AI event${total === 1 ? ' was' : 's were'} not queued in the last ${s.hours} h: ${parts.join(', ')}. They are still stored as events.`;
}

/** One sentence for the publish state, as the reviewer should read it. */
export function publishText(r: QualityReview): string {
  const p = r.publish;
  switch (p.state) {
    case 'sent': return 'Sent to the QA destination';
    case 'pending': return p.attempts ? `Queued for the QA destination · ${p.attempts} attempt${p.attempts === 1 ? '' : 's'} so far` : 'Queued for the QA destination';
    case 'failed': return `Sending failed${p.last_error ? `: ${p.last_error}` : ''}`;
    case 'not_published': return 'Approved · not published, no QA destination configured';
    case 'no_destination': return 'No QA destination is configured. Approving records the decision only.';
    // Where an AI event's decision went is its `outputs` (outputLines).
    case 'none': return '';
    default: return p.detail || p.state;
  }
}

/** One line per destination, as the reviewer should read it. "Approved" never reads as "sent". */
export function outputLines(r: QualityReview): string[] {
  const lines = (r.outputs || []).map(o => {
    const where = o.kind === 'labelstudio' ? `Label Studio (${o.destination})` : o.destination;
    switch (o.state) {
      case 'sent': return `Sent to ${where}`;
      case 'pending': case 'sending': case 'retrying':
        return `Queued for ${where}${o.attempts ? ` · ${o.attempts} attempt${o.attempts === 1 ? '' : 's'}` : ''}${o.last_error ? ` · last error: ${o.last_error}` : ''}`;
      case 'suppressed': return `Not sent to ${where}: ${o.last_error || 'cancelled'}`;
      case 'expired': return `Not sent to ${where}: gave up${o.last_error ? ` (${o.last_error})` : ''}`;
      default: return `Failed: ${where}${o.last_error ? ` · ${o.last_error}` : ''}`;
    }
  });
  if (r.output_note) lines.push(r.output_note);
  return lines;
}

/** "Expires in 3 days" / "Expires in 5 h" / "Expired". */
export function expiryText(expiresAt: string | null, now = Date.now()): string | null {
  if (!expiresAt) return null;
  const ms = Date.parse(expiresAt) - now;
  if (Number.isNaN(ms)) return null;
  if (ms <= 0) return 'Expired';
  const hours = ms / 3_600_000;
  if (hours < 48) return `Expires in ${Math.max(1, Math.floor(hours))} h`;
  return `Expires in ${Math.floor(hours / 24)} days`;
}

export const humanLabel = (key: string) => {
  const text = key.replace(/[_-]+/g, ' ').trim();
  return text ? text[0].toUpperCase() + text.slice(1) : key;
};
