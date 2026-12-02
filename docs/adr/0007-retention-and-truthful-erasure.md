# 0007: Minute-based retention, derived data bounded by footage, truthful erasure

Status: accepted — retrospective record of implemented behavior.
Recorded: 2026-11-22; source reviewed at `b15e1a8`.
Original approval date is not established by this record.

## Context

Footage lives in the recorder; search rows, timeline presence, AI events and
heatmaps live in other stores with their own lifecycles. Retention once had
day and minute spellings that could drift between services. Deletions span
several stores and two recording tracks, and any one of them can fail.

## Decision

Minutes are the canonical retention unit; days are accepted as an input
spelling of the same value. One module defines the appliance default and the
wording shown to people.

Derived records about a camera's footage stamp their own `expires_at` at
insert from that camera's footage retention: search rows, AI events, heatmaps
and timeline presence. Changing a camera's retention restamps its search rows.
Reads hide expired rows and sweeps delete them.

The search index is also bounded by coverage: a sweep compares rows with the
recorder's coverage and removes rows whose footage is gone. An unknown coverage
answer skips the camera, and a pass that would remove most of a camera's rows
refuses itself.

Purge and erasure paths cover every recording track and report what actually
happened; the audit trail records the real outcome rather than the request.

Deliberate exceptions keep their own clocks and gates: time-lapse stills may
outlive footage (behind their own capability), unresolved alerts have a long
age limit and an evidence hold, and training stills are durable until deleted.

## Alternatives

Keeping a days unit everywhere reintroduced drift between services. Computing
expiry only at read time would let expired rows accumulate. Trusting any
coverage answer would let a confused or unreachable recorder erase a camera's
index. Reporting a requested erasure as complete would make the audit trail
untrue when one store fails.

These tradeoffs follow from the current code comments; this record does not
claim a historical design review.

## Consequences

Retention changes propagate through each store's own mechanism, at segment or
sweep granularity, not to the second. A camera's derived data can briefly
outlive its footage until the next sweep, and the search proxy checks coverage
at query time for that reason when the recorder can be reached; during a
recorder outage it falls back to registry and timestamp checks. Copies already
delivered outside the appliance cannot be recalled by an erasure here. Partial
failures must be visible and retryable.

## Sources

- [Retention units](../../services/camera-mgmt/backend/services/retention_units.py).
- [Search store expiry](../../services/smartsearch/index/store.py) and [coverage sweep](../../services/smartsearch/index/coverage.py).
- [AI event expiry](../../services/camera-mgmt/backend/services/events/ai_events.py) and [timeline presence](../../services/camera-mgmt/backend/services/timeline.py).
- [Recording-track erasure](../../services/camera-mgmt/backend/services/nvr_client.py) and [whole-camera purge](../../services/camera-mgmt/backend/routers/nvr.py).
- [Search scope at query time](../../services/camera-mgmt/backend/services/search/search_scope.py).
- [NVR minute retention tests](../../services/nvr/tests/test_retention_minutes.py).
