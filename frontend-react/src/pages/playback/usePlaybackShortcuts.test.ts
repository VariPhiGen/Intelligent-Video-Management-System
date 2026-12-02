import { fireEvent, renderHook } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { usePlaybackShortcuts } from './usePlaybackShortcuts';

it('maps playback shortcuts and uses the latest callbacks', () => {
  const actions = { play: vi.fn(), previous: vi.fn(), next: vi.fn(), zoom: vi.fn(), bookmark: vi.fn(), blocked: false };
  const { rerender } = renderHook(({ value }) => usePlaybackShortcuts(value), { initialProps: { value: actions } });
  for (const key of [' ', '[', ']', '+', '-', 'b']) fireEvent.keyDown(window, { key });
  expect(actions.play).toHaveBeenCalledOnce(); expect(actions.previous).toHaveBeenCalledOnce();
  expect(actions.next).toHaveBeenCalledOnce(); expect(actions.zoom.mock.calls).toEqual([[0.5], [2]]);
  expect(actions.bookmark).toHaveBeenCalledOnce();
  const nextPlay = vi.fn(); rerender({ value: { ...actions, play: nextPlay } });
  fireEvent.keyDown(window, { key: 'k' }); expect(nextPlay).toHaveBeenCalledOnce();
});

it('leaves typing, focused controls, modifiers, and modal editing alone', () => {
  const play = vi.fn();
  const actions = { play, previous: vi.fn(), next: vi.fn(), zoom: vi.fn(), bookmark: vi.fn(), blocked: false };
  const { rerender } = renderHook(({ blocked }) => usePlaybackShortcuts({ ...actions, blocked }), { initialProps: { blocked: false } });
  const host = document.createElement('div'); document.body.appendChild(host);
  for (const tag of ['input', 'textarea', 'select', 'button', 'a', 'summary']) {
    const el = document.createElement(tag); host.appendChild(el); fireEvent.keyDown(el, { key: ' ' });
  }
  const editable = document.createElement('div'); editable.setAttribute('contenteditable', 'true'); host.appendChild(editable);
  fireEvent.keyDown(editable, { key: 'k' });
  fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
  fireEvent.keyDown(window, { key: 'k', repeat: true });
  rerender({ blocked: true }); fireEvent.keyDown(window, { key: 'k' });
  expect(play).not.toHaveBeenCalled(); host.remove();
});
