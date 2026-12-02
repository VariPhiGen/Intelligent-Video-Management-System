import type { TimelineMark } from './timelineMarks';

export interface MarkerGroup { marks: TimelineMark[]; start: number; end: number; x: number }

/** Group nearby event starts at the current pixel scale; presence remains duration bars. */
export function groupMarkers(marks: TimelineMark[], startMs: number, endMs: number, width: number): MarkerGroup[] {
  if (endMs <= startMs || width <= 0) return [];
  const events = marks.filter(m => m.row === 'event' && m.start * 1000 >= startMs && m.start * 1000 <= endMs)
    .sort((a, b) => a.start - b.start);
  const groups: MarkerGroup[] = [];
  for (const mark of events) {
    const x = (mark.start * 1000 - startMs) / (endMs - startMs) * width;
    const last = groups[groups.length - 1];
    // Bound a group by its first start, avoiding a chain spanning the whole view.
    if (last && x - last.x < 28) {
      last.marks.push(mark); last.end = Math.max(last.end, mark.end ?? mark.start);
    } else groups.push({ marks: [mark], start: mark.start, end: mark.end ?? mark.start, x });
  }
  return groups;
}

export function groupView(group: MarkerGroup, currentSpan: number) {
  // Narrow even when the events share an exact timestamp; the event list can
  // distinguish those once the timeline reaches its minimum zoom.
  const span = Math.max(30_000, Math.min(currentSpan / 3, (group.end - group.start) * 1000 + 30_000));
  const center = (group.start + group.end) * 500;
  return { start: center - span / 2, end: center + span / 2 };
}
