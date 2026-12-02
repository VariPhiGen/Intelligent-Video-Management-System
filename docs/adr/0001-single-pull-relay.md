# 0001: Single camera pull through the relay

Status: accepted — retrospective record of implemented behavior.
Recorded: 2026-11-22. Original approval date is not established by this record.

## Context

Independent recorder, viewer and analysis connections multiply camera load and spread credentials across services.

## Decision

MediaMTX owns the source connection for each configured stream. Consumers read relay URLs, while camera-mgmt manages source credentials. Main and sub streams can each have a source connection: single pull does not mean one connection total when both streams are enabled. Where enabled, the frames broker decodes a relay stream once and shares samples with analysis consumers.

## Alternatives

Allowing every consumer to pull the camera directly is simpler locally but duplicates load and credential handling. Independent relay decoders remain supported where the frame broker is not enabled.

## Consequences

The relay becomes a shared dependency. Consumers must tolerate disconnects and reconnect; camera reconciliation repairs relay state. Shared frame sampling reduces duplicate decoding but does not imply every consumer uses the broker.

## Sources

- [Relay control](../../services/camera-mgmt/backend/services/relay.py).
- [Frame broker](../../services/frames/broker/worker.py).
- [Architecture](../../CODE-MAP.md).
