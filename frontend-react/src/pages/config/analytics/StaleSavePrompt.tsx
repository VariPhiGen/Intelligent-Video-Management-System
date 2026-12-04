/**
 * StaleSavePrompt.tsx — shown when a Zones or AI save was refused because someone else changed this camera's (or
 * preset's) analytics after the tab loaded them (useAnalyticsDraft). Nothing was saved; the draft is still on screen.
 * The words are the brief's (docs/features/analytics-stale-save.md), so operators read the same sentence the API
 * returns to other clients.
 */
import type { DraftLoad } from './useAnalyticsDraft';

export const STALE_TEXT = "This camera's analytics were changed by someone else after you opened them. Reload to see "
  + 'the current zones and activities. Your unsaved changes will be lost.';

export function StaleSavePrompt({ onReload, onKeepEditing }: { onReload: () => void; onKeepEditing: () => void }) {
  return (
    <div className="cfg-note act-required" role="alert">
      <span>⟲</span>
      <span>
        <b>Not saved.</b> {STALE_TEXT}{' '}
        <span style={{ display: 'inline-flex', gap: 'var(--s2)', marginTop: 'var(--s2)' }}>
          <button className="btn-primary btn-sm" onClick={onReload}>Reload</button>
          <button className="btn-ghost btn-sm" onClick={onKeepEditing}>Keep editing</button>
        </span>
      </span>
    </div>
  );
}

/** "Loading…" or the load failure, in place of the editor's Save hint, so an unloaded config never looks saveable. */
export function DraftLoadNote({ load, onRetry }: { load: DraftLoad; onRetry: () => void }) {
  if (load.state === 'ready') return null;
  if (load.state === 'loading') return <div className="cfg-note" role="status"><span>…</span><span>Loading the stored configuration…</span></div>;
  return (
    <div className="cfg-note act-required" role="alert">
      <span>!</span>
      <span>
        <b>Could not load the stored configuration</b> — {load.message}. Nothing can be saved until it loads.{' '}
        <button className="btn-ghost btn-sm" onClick={onRetry}>Try again</button>
      </span>
    </div>
  );
}
