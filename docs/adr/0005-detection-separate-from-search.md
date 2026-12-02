# 0005: Separate detection from search indexing, with one detection owner

Status: accepted — retrospective record of implemented behavior.
Recorded: 2026-11-22; source reviewed at `b15e1a8`.
Original approval date is not established by this record.

## Context

Finding objects in video and storing them for search have different costs.
Detection scales with the frames sampled and the model size; indexing scales
with the number of objects kept, their embeddings and their retention. Both
once ran inside the search service. A second detection engine (a DeepStream
pipeline) can also produce the same observations, presence and activity events.

## Decision

Detection, tracking, plate reading and the indexing policy run in the
`analytics` service. The `smartsearch` service receives finished observations,
embeds them, deduplicates them, stores them and answers queries. The two run
behind separate deployment profiles and are fed by the shared frame broker
described in [ADR 0001](0001-single-pull-relay.md).

Exactly one engine owns detection for every camera, decided by one setting
(`DEEPSTREAM_SYNC_ENABLED`). The API refuses writes from the engine that does
not own a camera: presence segments from the wrong engine, and DeepStream
search observations while CPU analytics is the engine.

## Alternatives

Keeping detection inside the search service couples two resources that need to
scale independently. Letting both engines report for one camera would index
every object twice and duplicate timeline presence and activity events. A
per-camera engine choice was not adopted in the reviewed code; ownership is
appliance-wide.

The rationale above is taken from the current code comments and the
architecture map; this record does not claim a historical design review.

## Consequences

With CPU analytics as the detection owner, a deployment that runs search
without analytics indexes nothing while every container reports healthy. The
exception is DeepStream as the owner: it posts observations to the index
through the API, so search indexes without the analytics service. Either way,
detection state must be visible on its own
(Administration → System health reads the analytics service's health). The
search service no longer samples frames at all and refuses to start if asked
to, so detection has exactly one source and the delivery address to the index
is part of the default deployment configuration. Switching the
detection owner moves all AI for every camera at once; motion detection is not
part of either engine.

## Sources

- [Architecture map](../../CODE-MAP.md) (its note that an overlay sets the sink URL is out of date; see the Compose files).
- [Default deployment wiring](../../docker-compose.yml) and [analytics overlay](../../docker-compose.analytics.yml).
- [Detection owner rules](../../services/camera-mgmt/backend/services/analytics/detection_engine.py).
- [Analytics registration](../../services/camera-mgmt/backend/services/analytics/analytics_client.py).
- [DeepStream observation ingest](../../services/camera-mgmt/backend/routers/search_ingest.py).
- [Detection status for administrators](../../services/camera-mgmt/backend/routers/analytics_engine.py).
- [Engine rule tests](../../services/camera-mgmt/tests/test_detection_engine.py).
