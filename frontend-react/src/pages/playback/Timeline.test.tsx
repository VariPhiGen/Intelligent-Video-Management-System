import { fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { Timeline } from './Timeline';
import type { TimelineMark } from './timelineMarks';

const mark: TimelineMark = {
  id: 'p1', row: 'person', start: 100, end: 120, seekAt: 97,
  activity: 'presence:person', label: 'Person', color: '#6366f1', zone: null,
  objectClass: null, confidence: null,
};
beforeEach(() => {
  const ctx = new Proxy({}, { get: () => vi.fn() });
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(ctx as CanvasRenderingContext2D);
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
    left: 100, top: 10, width: 1000, height: 112, right: 1100, bottom: 122, x: 100, y: 10, toJSON: () => ({}),
  });
});

it('labels tracks and keeps marker clicks aligned after adding the label gutter', () => {
  const onMarkClick = vi.fn(), onSeek = vi.fn();
  const { container } = render(<Timeline viewStart={0} viewEnd={200_000}
    range={null} gaps={[]} playhead={null} marks={[mark]} presenceRows={['person']}
    onMarkClick={onMarkClick} onSeek={onSeek} onViewChange={vi.fn()} />);
  expect(screen.getByText('Recording')).toBeInTheDocument();
  expect(screen.getByText('People')).toBeInTheDocument();
  expect(screen.getByText('AI events')).toBeInTheDocument();
  fireEvent.click(container.querySelector('.pb-timeline')!, { clientX: 650, clientY: 80 });
  expect(onMarkClick).toHaveBeenCalledWith(mark);
  expect(onSeek).not.toHaveBeenCalled();
});

it('uses minute ticks at five-minute zoom and preserves ordinary seeking', () => {
  const onSeek = vi.fn();
  const { container } = render(<Timeline viewStart={0} viewEnd={300_000}
    range={null} gaps={[]} playhead={null} onSeek={onSeek} onViewChange={vi.fn()} />);
  expect(container.querySelectorAll('.pb-labels span')).toHaveLength(6);
  fireEvent.click(container.querySelector('.pb-timeline')!, { clientX: 600, clientY: 30 });
  expect(onSeek).toHaveBeenCalledWith(150, expect.any(Number), undefined);
});

it('zooms a crowded group and lets the operator choose an event without seeking the wrong one', () => {
  const onMarkClick = vi.fn(), onSeek = vi.fn(), onViewChange = vi.fn();
  const events = [{ ...mark, row: 'event' as const, id: 'e1', label: 'Entry' },
    { ...mark, row: 'event' as const, start: 102, id: 'e2', label: 'Intrusion' }];
  render(<Timeline viewStart={0} viewEnd={200_000} range={null} gaps={[]} playhead={null}
    marks={events} onMarkClick={onMarkClick} onSeek={onSeek} onViewChange={onViewChange} />);
  fireEvent.click(screen.getByRole('button', { name: '2 grouped events — zoom in' }));
  expect(onViewChange).toHaveBeenCalled(); expect(onSeek).not.toHaveBeenCalled();
  fireEvent.click(within(screen.getByRole('group', { name: 'Grouped events' })).getByRole('button', { name: /Intrusion/ }));
  expect(onMarkClick).toHaveBeenCalledWith(events[1]);
  expect(screen.queryByRole('group', { name: 'Grouped events' })).not.toBeInTheDocument();
});

it('opens a bookmark pin without triggering timeline seek', () => {
  const onBookmarkClick = vi.fn(), onSeek = vi.fn();
  render(<Timeline viewStart={0} viewEnd={200_000} range={null} gaps={[]} playhead={null}
    bookmarks={[{ id: 'b1', at: 100, title: 'Arrival' }]} onBookmarkClick={onBookmarkClick}
    onSeek={onSeek} onViewChange={vi.fn()} />);
  fireEvent.click(screen.getByRole('button', { name: 'Bookmark: Arrival' }));
  expect(onBookmarkClick).toHaveBeenCalledWith('b1'); expect(onSeek).not.toHaveBeenCalled();
});

it('does not show an empty preview card when previews are disabled', () => {
  const { container } = render(<Timeline viewStart={0} viewEnd={200_000}
    range={{ earliest: 0, latest: 200 }} gaps={[]} playhead={null}
    onSeek={vi.fn()} onViewChange={vi.fn()} />);
  fireEvent.mouseMove(container.querySelector('.pb-timeline')!, { clientX: 650, clientY: 40 });
  expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
});
