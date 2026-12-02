import { useEffect, useRef } from 'react';

export function usePlaybackShortcuts(actions: {
  play: () => void; previous: () => void; next: () => void;
  zoom: (factor: number) => void; bookmark: () => void;
  blocked: boolean;
}) {
  const current = useRef(actions);
  current.current = actions;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.repeat || e.ctrlKey || e.metaKey || e.altKey || current.current.blocked) return;
      const target = e.target instanceof HTMLElement ? e.target : null;
      if (target?.closest('input, textarea, select, button, a, summary, [contenteditable]:not([contenteditable="false"]), [role="dialog"], .modal')) return;
      const key = e.key.toLowerCase();
      const action = key === ' ' || key === 'k' ? current.current.play
        : key === '[' ? current.current.previous : key === ']' ? current.current.next
        : key === '+' || key === '=' ? () => current.current.zoom(0.5)
        : key === '-' ? () => current.current.zoom(2)
        : key === 'b' ? current.current.bookmark : null;
      if (action) { e.preventDefault(); action(); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
}
