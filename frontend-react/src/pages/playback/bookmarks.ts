import { useCallback, useEffect, useRef, useState } from 'react';
import { apiFetch } from '@/lib/api';

export interface Bookmark { id: string; camera: string; at: number; title: string; note: string; created_at: string }
export function useBookmarks(camera: string) {
  const [items, setItems] = useState<Bookmark[]>([]);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [truncated, setTruncated] = useState(false);
  const version = useRef(0);
  const reload = useCallback(async () => {
    const revision = ++version.current;
    setLoading(true);
    try {
      const data = await apiFetch<{ bookmarks: Bookmark[]; truncated: boolean }>(`/playback/bookmarks?${new URLSearchParams({ camera })}`);
      if (version.current !== revision) return;
      setItems(data.bookmarks); setTruncated(data.truncated); setError('');
    } catch (e) { if (version.current === revision) setError(e instanceof Error ? e.message : 'Could not load bookmarks'); }
    finally { if (version.current === revision) setLoading(false); }
  }, [camera]);
  useEffect(() => { setItems([]); void reload(); return () => { version.current++; }; }, [reload]);
  const save = async (at: number, title: string, note: string, id?: string) => {
    await apiFetch(`/playback/bookmarks${id ? `/${encodeURIComponent(id)}` : ''}`, {
      method: id ? 'PATCH' : 'POST', body: JSON.stringify(id ? { title, note } : { camera, at, title, note }),
    });
    await reload();
  };
  const remove = async (id: string) => {
    await apiFetch(`/playback/bookmarks/${encodeURIComponent(id)}`, { method: 'DELETE' });
    await reload();
  };
  return { items, error, loading, truncated, reload, save, remove };
}
