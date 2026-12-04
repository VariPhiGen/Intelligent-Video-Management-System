/**
 * useAnalyticsDraft.ts — the stored config a Zones or AI tab edits, the revision it was loaded at, and a save that
 * is refused when someone else changed the config first (docs/features/analytics-stale-save.md).
 *
 * The tab builds its draft from THIS load (`onLoaded`), not from the camera prop: the prop is refreshed by a 15 s
 * poll, so a draft seeded from it could be drawn against one config and saved with another's revision. The load
 * and the revision always travel together.
 *
 * Until the load succeeds there is nothing to save against — `ready` is false and the tab disables Save. Saving an
 * empty draft over a config that simply failed to load would erase it.
 *
 * On a stale save (412) nothing was stored. `stale` turns on, the tab shows the reload prompt and keeps the draft.
 * `reload()` discards the draft and loads the current config; `keepEditing()` only hides the prompt — the next Save
 * is checked against the same old revision and refused again, until the operator reloads.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import type { AnalyticsConfig } from '@/lib/types';
import { isStaleSave, type AnalyticsTarget, type LoadedAnalytics } from './analyticsTarget';

export type DraftLoad =
  | { state: 'loading' }
  | { state: 'error'; message: string }
  | { state: 'ready'; config: AnalyticsConfig; revision: string };

export function useAnalyticsDraft(target: AnalyticsTarget, onLoaded: (config: AnalyticsConfig) => void) {
  const [load, setLoad] = useState<DraftLoad>({ state: 'loading' });
  const [stale, setStale] = useState(false);
  const [attempt, setAttempt] = useState(0);
  // The latest callbacks without re-running the load effect: the tab passes a fresh closure each render.
  const seed = useRef(onLoaded);
  seed.current = onLoaded;
  const targetRef = useRef(target);
  targetRef.current = target;

  useEffect(() => {
    let alive = true;
    setLoad({ state: 'loading' });
    targetRef.current.load().then(
      (got: LoadedAnalytics) => {
        if (!alive) return;
        seed.current(got.config);
        setLoad({ state: 'ready', config: got.config, revision: got.revision });
        setStale(false);
      },
      (e: any) => { if (alive) setLoad({ state: 'error', message: e?.message || 'Could not load the stored configuration' }); },
    );
    return () => { alive = false; };
    // One load per mount and per explicit reload. The tab is keyed by camera and view, so a different target is a
    // different mount.
  }, [attempt]);

  /** Save `cfg` against the loaded revision. Resolves true when stored; false when refused as stale (the prompt is
   *  now showing). Any other failure rejects, for the tab to report as it does today. */
  const save = useCallback(async (cfg: AnalyticsConfig): Promise<boolean> => {
    if (load.state !== 'ready') throw new Error('The stored configuration has not loaded yet');
    try {
      const saved = await targetRef.current.save(cfg, load.revision);
      setLoad({ state: 'ready', config: saved.config, revision: saved.revision });
      return true;
    } catch (e) {
      if (isStaleSave(e)) { setStale(true); return false; }
      throw e;
    }
  }, [load]);

  return {
    load,
    ready: load.state === 'ready',
    /** The config the draft was built from (empty until loaded). */
    stored: load.state === 'ready' ? load.config : null,
    stale,
    save,
    reload: () => setAttempt(n => n + 1),
    keepEditing: () => setStale(false),
  };
}
