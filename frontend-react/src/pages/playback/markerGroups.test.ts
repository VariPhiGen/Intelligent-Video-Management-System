import { expect, it } from 'vitest';
import { groupMarkers, groupView } from './markerGroups';
import type { TimelineMark } from './timelineMarks';

const mark = (id: string, start: number): TimelineMark => ({ id, row: 'event', start, end: null, seekAt: start,
  activity: 'intrusion', label: 'Intrusion', color: '#f00', zone: null, objectClass: null, confidence: null });

it('groups close starts at overview scale and separates them when zoomed in', () => {
  const marks = [mark('a', 100), mark('b', 110), mark('c', 800)];
  expect(groupMarkers(marks, 0, 1000_000, 1000).map(g => g.marks.length)).toEqual([2, 1]);
  expect(groupMarkers(marks, 90_000, 130_000, 1000).map(g => g.marks.length)).toEqual([1, 1]);
});

it('keeps distant events, presence, and buffered offscreen starts out of a group', () => {
  const marks = [mark('outside', -1), mark('a', 10), mark('b', 35), mark('c', 60), { ...mark('p', 10), row: 'person' as const }];
  expect(groupMarkers(marks, 0, 1000_000, 1000).map(g => g.marks.map(m => m.id))).toEqual([['a', 'b'], ['c']]);
});

it('offers a bounded zoom even for events at the same instant', () => {
  const group = groupMarkers([mark('a', 100), mark('b', 100)], 0, 1000_000, 1000)[0];
  const view = groupView(group, 1000_000);
  expect(view.end - view.start).toBe(30_000);
  expect(view.start).toBeLessThan(100_000);
  expect(view.end).toBeGreaterThan(100_000);
});
