import { useState } from 'react';
import { Modal } from '@/components/Modal';
import { useToast } from '@/components/Toast';
import { apiBlob } from '@/lib/api';
import { fmtWall } from './coverage';
import type { Bookmark, useBookmarks } from './bookmarks';

function download(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a'); a.href = url; a.download = name; a.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function BookmarkPanel({ data, camera, onOpen, draft, onDraft }: {
  data: ReturnType<typeof useBookmarks>; camera: string;
  onOpen: (bookmark: Bookmark) => void;
  draft: { at: number; bookmark?: Bookmark } | null;
  onDraft: (draft: { at: number; bookmark?: Bookmark } | null) => void;
}) {
  const toast = useToast();
  const [deleting, setDeleting] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  async function remove(id: string) {
    setBusy(id);
    try { await data.remove(id); setDeleting(null); toast('Bookmark deleted'); }
    catch (e) { toast(e instanceof Error ? e.message : 'Could not delete bookmark', 'err'); }
    finally { setBusy(null); }
  }
  async function clip(bookmark: Bookmark) {
    setBusy(bookmark.id);
    try {
      const query = new URLSearchParams({ camera, timestamp: new Date(bookmark.at * 1000).toISOString(), before: '10', after: '10', format: 'mp4' });
      download(await apiBlob(`/nvr/clip?${query}`), `${camera}-${Math.floor(bookmark.at)}.mp4`);
    } catch (e) { toast(e instanceof Error ? e.message : 'Could not download clip', 'err'); }
    finally { setBusy(null); }
  }
  return <section className="pb-bookmarks" aria-label="My bookmarks">
    <div className="pb-marker-heading"><strong>My bookmarks</strong>
      <span className="hint">Saved to your account · bookmarks do not keep footage past retention</span>
      <button className="btn-ghost btn-sm" disabled={!data.items.length || data.loading || !!data.error}
        onClick={() => download(new Blob([JSON.stringify({ camera, bookmarks: data.items }, null, 2)], { type: 'application/json' }), `${camera}-bookmarks.json`)}>Export bookmarks & notes</button>
    </div>
    {data.loading ? <div role="status">Loading bookmarks…</div>
      : data.error ? <div role="alert">{data.error} <button className="btn-ghost btn-sm" onClick={() => void data.reload()}>Retry bookmarks</button></div>
      : !data.items.length ? <div className="hint">No bookmarks yet. Use “Bookmark” or press B to save the current moment.</div> : null}
    {data.truncated && <div className="hint">Showing the first 1,000 bookmarks for this camera.</div>}
    <div className="pb-activity-items">{data.items.map(b => <div key={b.id} className="pb-bookmark-row">
      <div><strong>{b.title}</strong><div className="hint">{fmtWall(b.at)}</div>
        {b.note && <p className="pb-bookmark-note">{b.note}</p>}</div>
      <div className="pb-marker-actions">
        <button className="btn-primary btn-sm" onClick={() => onOpen(b)}>Open</button>
        <button className="btn-ghost btn-sm" disabled={busy != null} onClick={() => onDraft({ at: b.at, bookmark: b })}>Edit</button>
        <button className="btn-ghost btn-sm" disabled={busy != null} onClick={() => void clip(b)}>{busy === b.id ? 'Working…' : 'Download clip ±10s'}</button>
        {deleting === b.id ? <>
          <span>Delete bookmark?</span>
          <button className="btn-ghost btn-sm" disabled={busy != null} onClick={() => void remove(b.id)}>Yes, delete</button>
          <button className="btn-ghost btn-sm" disabled={busy != null} onClick={() => setDeleting(null)}>Cancel</button>
        </> : <button className="btn-ghost btn-sm" disabled={busy != null} onClick={() => setDeleting(b.id)}>Delete</button>}
      </div>
    </div>)}</div>
    {draft && <BookmarkEditor key={`${draft.bookmark?.id ?? 'new'}:${draft.at}`} at={draft.at} bookmark={draft.bookmark}
      onClose={() => onDraft(null)} onSave={data.save} />}
  </section>;
}

function BookmarkEditor({ at, bookmark, onClose, onSave }: {
  at: number; bookmark?: Bookmark; onClose: () => void;
  onSave: (at: number, title: string, note: string, id?: string) => Promise<void>;
}) {
  const [title, setTitle] = useState(bookmark?.title ?? '');
  const [note, setNote] = useState(bookmark?.note ?? '');
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  async function save(e: React.FormEvent) {
    e.preventDefault(); if (!title.trim() || busy) return;
    setBusy(true); setError('');
    try { await onSave(at, title.trim(), note, bookmark?.id); onClose(); }
    catch (e) { setError(e instanceof Error ? e.message : 'Could not save bookmark'); }
    finally { setBusy(false); }
  }
  return <Modal open title={bookmark ? 'Edit bookmark' : 'Bookmark this moment'} onClose={() => { if (!busy) onClose(); }}>
    <form onSubmit={save} style={{ display: 'grid', gap: 12 }}>
      <div className="hint">{fmtWall(at)}</div>
      <label>Title<input autoFocus required maxLength={120} value={title} disabled={busy}
        onChange={e => setTitle(e.target.value)} style={{ display: 'block', width: '100%' }} /></label>
      <label>Notes<textarea maxLength={4000} rows={4} value={note} disabled={busy}
        onChange={e => setNote(e.target.value)} style={{ display: 'block', width: '100%' }} /></label>
      {error && <div role="alert">{error}</div>}
      <div className="pb-marker-actions"><button className="btn-primary btn-sm" disabled={busy || !title.trim()}>{busy ? 'Saving…' : 'Save bookmark'}</button>
        <button type="button" className="btn-ghost btn-sm" disabled={busy} onClick={onClose}>Cancel</button></div>
    </form>
  </Modal>;
}
