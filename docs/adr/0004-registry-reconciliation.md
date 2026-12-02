# 0004: Persist registry decisions and reconcile runtime state

Status: accepted — retrospective record of implemented behavior.
Recorded: 2026-11-22; source reviewed at `b15e1a8`.
Original approval date is not established by this record.

## Context

The registry persists camera configuration, while downstream services retain
runtime registrations that can disappear on restart. A registry update and an
HTTP call to another service cannot be treated as one database transaction.
A temporarily unavailable recorder or relay must not erase an operator's
saved configuration or require every camera to be manually added again.

## Decision

Persist intended configuration in the registry and push immediate downstream
changes from the appropriate endpoint/service hooks. Periodic reconciliation
reasserts desired state and repairs drift after failed synchronization or a
restart. Reconciliation is not authority to invent new operator choices.

Keep service-specific ownership boundaries. Some analysis reconciliation loops
only act on names known to this registry and deliberately leave other names
alone. A deleted camera has no row from which those loops can derive cleanup:
its deletion handler must explicitly unregister consumers and the frame
producer. Do not generalize reconciliation into a guarantee that every failed
deletion will eventually be repaired.

## Alternatives

Requiring every downstream call to succeed before accepting a registry change
would couple configuration availability to all participating services. Using
only immediate hooks would lose registrations after runtime restarts. Using
only periodic reconciliation would delay ordinary changes and miss deletion
cases where the source row is gone.

These tradeoffs follow from the current hooks, loops and their explanatory
comments; this record does not claim a historical design meeting considered
every alternative listed here.

## Consequences

A successful save establishes registry state, not proof that every consumer is
already synchronized. Health and audit must represent downstream failures
honestly. Retries and reconciliation need idempotent operations and appropriate
coordination; they do not provide a distributed transaction or exactly-once
execution. Erasure needs explicit outcome reporting and its own verification.

Synchronization switches, intervals and connectivity affect recovery. A loop
cannot restore footage that was never recorded or already deleted. Service
specific exceptions must remain visible rather than hidden behind a blanket
claim of eventual consistency.

## Sources

- [Camera hooks and deletion cleanup](../../services/camera-mgmt/backend/routers/cameras.py).
- [NVR synchronization](../../services/camera-mgmt/backend/services/nvr_client.py).
- [Motion reconciliation](../../services/camera-mgmt/backend/services/analytics/motion_client.py).
- [Analytics synchronization](../../services/camera-mgmt/backend/services/analytics/analytics_client.py).
- [Health and reconnect coordination](../../services/camera-mgmt/backend/services/health.py).
- [AI removal regression coverage](../../services/camera-mgmt/tests/test_ai_teardown_on_delete.py).
