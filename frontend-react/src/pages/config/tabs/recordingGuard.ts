/** AI activities require recording (docs/features/ai-requires-recording.md).
 *
 *  The SPA's copy of services/recording_guard.py, so the AI and Recording tabs
 *  can disable what the API would refuse and say why BEFORE the operator
 *  tries. The API still decides: a stale page gets its 409 and shows the
 *  same sentence.
 *
 *  Activities only. Smart Search and motion stay independent of recording on
 *  purpose (see RecordingTab's "AI still on" banner, aiStillOn.ts).
 */
import type { AnalyticsConfig, PtzPreset } from '@/lib/types';

export const NEEDS_RECORDING =
  'Turn recording on for this camera first. AI events without a recording have no frame to review and no clip to play.';

/** Would saving this many activities be refused? `=== false`: a payload that
 *  omits `recording` (an older backend) is not treated as recording off. */
export function activitiesBlocked(recording: boolean | undefined, activities: number): boolean {
  return activities > 0 && recording === false;
}

/** The camera's own activities plus every PTZ preset's: a camera whose AI
 *  follows its presets runs theirs, not its own. */
export function activityTotal(config: AnalyticsConfig | null | undefined,
                              presets?: Pick<PtzPreset, 'ai'>[] | null): number {
  const own = config?.activities?.length ?? 0;
  return own + (presets || []).reduce((n, p) => n + (p.ai?.rules ?? 0), 0);
}

/** Why recording cannot be turned off, or null. Same wording as the API's 409. */
export function recordingOffRefusal(activities: number): string | null {
  if (!activities) return null;
  return `This camera runs ${activities} AI ${activities === 1 ? 'activity' : 'activities'}. `
    + 'Remove them on the AI tab first: AI events without a recording have no frame to review and no clip to play.';
}
