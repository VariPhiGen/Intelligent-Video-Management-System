import { useEffect, useRef, useState } from 'react';
import { apiBlob } from '@/lib/api';

/** Debounced, bounded cache. Stale queued work is skipped; only one extraction
 * runs at a time. Aborting a browser fetch would not stop ffmpeg on the NVR. */
export function useSnapshotPreview(camera: string, at: number | null) {
  const cache = useRef(new Map<string, { url: string; at: number }>());
  const queue = useRef<Promise<void>>(Promise.resolve());
  const [preview, setPreview] = useState<{ key: string; url?: string; at: number; error?: boolean } | null>(null);
  const key = at == null ? null : `${camera}:${Math.floor(at / 5)}`;
  useEffect(() => {
    if (at == null || !key) return;
    let cancelled = false;
    const seconds = Math.floor(at);
    const cached = cache.current.get(key);
    if (cached) { setPreview({ key, ...cached }); return; }
    setPreview({ key, at: seconds });
    const timer = window.setTimeout(() => {
      queue.current = queue.current.then(async () => {
        if (cancelled) return;
        try {
          const query = new URLSearchParams({ camera, timestamp: new Date(seconds * 1000).toISOString(), quality: '45' });
          const blob = await apiBlob(`/nvr/snapshot?${query}`);
          if (cancelled) return;
          const entry = { url: URL.createObjectURL(blob), at: seconds };
          cache.current.set(key, entry);
          if (cache.current.size > 30) {
            const oldest = cache.current.keys().next().value!;
            URL.revokeObjectURL(cache.current.get(oldest)!.url); cache.current.delete(oldest);
          }
          setPreview({ key, ...entry });
        } catch { if (!cancelled) setPreview({ key, at: seconds, error: true }); }
      });
    }, 600);
    return () => { cancelled = true; window.clearTimeout(timer); };
    // The five-second bucket limits extraction while hovering a tiny region.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [camera, key]);
  useEffect(() => () => {
    cache.current.forEach(entry => URL.revokeObjectURL(entry.url)); cache.current.clear();
  }, [camera]);
  return key && preview?.key === key ? preview : null;
}
