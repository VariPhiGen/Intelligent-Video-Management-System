import { fireEvent, render, screen, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { MarkerPanel, marksInView } from './MarkerPanel';
import type { TimelineMark } from './timelineMarks';

const mark: TimelineMark = {
  id: 'person-1', row: 'person', start: 100, end: 120, seekAt: 97,
  activity: 'presence:person', label: 'Person', color: '#6366f1',
  zone: 'Gate', objectClass: 'person', confidence: 0.95,
};
const props = {
  marks: [mark], kinds: ['person' as const], hidden: new Set<string>(), status: 'ready' as const,
  truncated: false, selected: null, onToggle: vi.fn(), onReset: vi.fn(), onSelect: vi.fn(),
  onZoom: vi.fn(), onDismiss: vi.fn(), onRetry: vi.fn(),
};

it('includes overlapping periods but excludes buffered markers outside the view', () => {
  const earlier = { ...mark, id: 'earlier', start: 10, end: 20 };
  const later = { ...mark, id: 'later', start: 300, end: 320 };
  expect(marksInView([earlier, mark, later], { start: 110_000, end: 200_000 })).toEqual([mark]);
});

it('makes filters explicit and provides a way out when all types are hidden', () => {
  render(<MarkerPanel {...props} hidden={new Set(['presence:person'])} />);
  expect(screen.getByRole('checkbox', { name: /Person 1/ })).not.toBeChecked();
  expect(screen.getByRole('status')).toHaveTextContent('All activity types are hidden');
  fireEvent.click(screen.getByRole('button', { name: 'Show all / Reset filters' }));
  expect(props.onReset).toHaveBeenCalled();
  fireEvent.click(screen.getByRole('checkbox', { name: /Person 1/ }));
  expect(props.onToggle).toHaveBeenCalledWith('presence:person');
});

it('lets an operator select activity from the list and act on persistent details', () => {
  render(<MarkerPanel {...props} selected={mark} />);
  const details = screen.getByRole('generic', { name: 'Selected activity' });
  expect(details).toHaveTextContent('Duration: 20 seconds');
  expect(details).toHaveTextContent('Zone: Gate');
  fireEvent.click(within(details).getByRole('button', { name: 'Play from here' }));
  expect(props.onSelect).toHaveBeenCalledWith(mark);
  fireEvent.click(within(details).getByRole('button', { name: 'Zoom to activity' }));
  expect(props.onZoom).toHaveBeenCalledWith(mark);
  fireEvent.click(screen.getByText('Browse activity (1)'));
  fireEvent.click(within(screen.getByRole('group', { name: 'Activity in this time range' })).getByRole('button'));
  expect(props.onSelect).toHaveBeenCalledWith(mark);
});

it('distinguishes failed loading from an empty period and offers retry', () => {
  const { rerender } = render(<MarkerPanel {...props} marks={[]} status="error" />);
  expect(screen.getByRole('status')).toHaveTextContent('Could not refresh activity');
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
  expect(props.onRetry).toHaveBeenCalled();
  rerender(<MarkerPanel {...props} marks={[]} status="ready" />);
  expect(screen.getByRole('status')).toHaveTextContent('No activity in this period');
  rerender(<MarkerPanel {...props} marks={[]} status="loading" />);
  expect(screen.getByRole('status')).toHaveTextContent('Loading activity');
});
