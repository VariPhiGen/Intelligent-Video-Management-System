/**
 * analyticsTarget.ts — WHERE the Zones & AI tabs read and save a config: the whole camera, or one preset of a PTZ
 * camera (each preset is a fixed-camera view with its own zones and rules — backend services/ptz_views). The tabs
 * stay the same; only the target changes: where the config is read and PUT, and which picture to draw on (a preset's
 * own reference picture, not wherever the camera happens to point now).
 *
 * Every load carries the config's REVISION, and every save sends the revision its draft was drawn against as
 * `If-Match`. A save after someone else's change is refused with 412 `analytics_stale` and changes nothing
 * (docs/features/analytics-stale-save.md); the tab then offers to reload. A save answers with the stored config and
 * its new revision, so the same tab can save again without reloading.
 */
import { ApiError, apiFetch } from '@/lib/api';
import type { AnalyticsConfig, Camera, PtzPreset } from '@/lib/types';

/** A stored config and the revision it is at. */
export interface LoadedAnalytics {
  config: AnalyticsConfig;
  revision: string;
}

export interface AnalyticsTarget {
  key: string;
  label: string;
  /** The stored config and its revision — what a tab's draft is built from. */
  load(): Promise<LoadedAnalytics>;
  /** Save `cfg` if the stored config is still at `revision`; resolves to what is stored now. Rejects with an
   *  ApiError of status 412 (see isStaleSave) when someone else changed it first. */
  save(cfg: AnalyticsConfig, revision: string): Promise<LoadedAnalytics>;
  /** The picture the editor draws over. */
  snapshotPath: string;
  /** Replace that picture with a new one before the editor reloads it. Only a preset has one: its picture is a STORED
   *  reference, so re-reading it shows the same image forever ("Refresh frame" that does nothing). The camera's own
   *  snapshot is live already and needs nothing here. Rejects with the backend's reason (e.g. not at the preset). */
  retakePicture?: () => Promise<void>;
  preset?: PtzPreset;
}

const EMPTY: AnalyticsConfig = { regions: {}, activities: [] };

/** The PUT options for a save drawn against `revision` (an HTTP entity tag is quoted). */
function putIfMatch(cfg: AnalyticsConfig, revision: string): RequestInit {
  return { method: 'PUT', body: JSON.stringify(cfg), headers: { 'If-Match': `"${revision}"` } };
}

/** Was this save refused because the config changed after the draft was loaded? (Not the recording-off 409.) */
export const isStaleSave = (e: unknown): boolean => e instanceof ApiError && e.status === 412;

const fromCamera = (c: Camera): LoadedAnalytics => ({ config: c.analytics_config || EMPTY, revision: c.analytics_revision });
type PresetAnalytics = { analytics_config: AnalyticsConfig | null; revision: string };
const fromPreset = (r: PresetAnalytics): LoadedAnalytics => ({ config: r.analytics_config || EMPTY, revision: r.revision });

export function cameraTarget(camera: Camera): AnalyticsTarget {
  return {
    key: 'camera', label: camera.name || camera.slug,
    load: async () => fromCamera(await apiFetch<Camera>(`/cameras/${camera.id}`)),
    save: async (cfg, revision) => fromCamera(await apiFetch<Camera>(`/cameras/${camera.id}/analytics`, putIfMatch(cfg, revision))),
    snapshotPath: `/cameras/${camera.id}/snapshot`,
  };
}

export function presetTarget(camera: Camera, preset: PtzPreset, night = false): AnalyticsTarget {
  const base = `/cameras/${camera.id}/ptz/presets/${encodeURIComponent(preset.token)}`;
  return {
    key: `preset:${preset.id || preset.token}`, label: preset.name || `Preset ${preset.token}`, preset,
    load: async () => fromPreset(await apiFetch<PresetAnalytics>(`${base}/analytics`)),
    save: async (cfg, revision) => fromPreset(await apiFetch<PresetAnalytics>(`${base}/analytics`, putIfMatch(cfg, revision))),
    snapshotPath: `${base}/reference${night ? '?night=1' : ''}`,
    retakePicture: async () => { await apiFetch(`${base}/reference`, { method: 'POST' }); },
  };
}

/** A preset's counts for the picker / list: "2 zones · 1 rule". */
export function aiText(p: Pick<PtzPreset, 'ai'>): string {
  const a = p.ai;
  if (!a || (!a.zones && !a.tripwires && !a.rules)) return 'no AI';
  const parts = [];
  if (a.zones) parts.push(`${a.zones} zone${a.zones === 1 ? '' : 's'}`);
  if (a.tripwires) parts.push(`${a.tripwires} tripwire${a.tripwires === 1 ? '' : 's'}`);
  parts.push(`${a.rules} rule${a.rules === 1 ? '' : 's'}`);
  return parts.join(' · ');
}

/** Does this camera's AI follow its presets? (any preset with a rule — the backend's rule) */
export const followsPresets = (presets: PtzPreset[] | null | undefined) => (presets || []).some(p => (p.ai?.rules || 0) > 0);

/** The view moved under this preset's zones: a short flag for lists ("check zones" — its rules are paused). */
export function reviewText(p: Pick<PtzPreset, 'review'>): string | null {
  const r = p.review;
  if (!r) return null;
  if (r.state === 'awaiting_picture') return 'check zones — waiting for a picture of the new view';
  return r.paused ? 'check zones — rules paused' : 'zones moved with the view';
}
