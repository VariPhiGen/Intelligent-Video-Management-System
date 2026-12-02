# 0002: Canonical recording track fan-out

Status: accepted — retrospective record of implemented behavior.
Recorded: 2026-11-22. Original approval date is not established by this record.

## Context

A camera can have a main stream and an optional recorded sub stream. Operations that use only its slug leave the sub stream recording, retained or unerased.

## Decision

Use tracks_for for the canonical recording set and apply recording operations to every intended track. Keep the main recording name equal to the camera slug; the sub is additive. Relay ownership uses relay_tracks_for and relay_names, because an unrecorded resolved sub may still be needed on demand for live viewing.

## Alternatives

Duplicating sub-track conditionals in each caller lets recording, retention and removal drift. A second camera row would confuse camera identity and permissions.

## Consequences

Callers share one definition of recording identity. Sub retention remains separately resolved and bounded by main retention. Whole-camera erasure must cover both tracks and audit actual outcomes; relay-only paths must not be treated as recorder orphans.

## Sources

- [Track definitions](../../services/camera-mgmt/backend/services/tracks.py).
- [NVR client](../../services/camera-mgmt/backend/services/nvr_client.py).
- [Camera operations](../../services/camera-mgmt/backend/routers/cameras.py).
