# 0006: The API is the authenticated surface; capabilities are enforced by routes

Status: accepted — retrospective record of implemented behavior.
Recorded: 2026-11-22; source reviewed at `b15e1a8`.
Original approval date is not established by this record.

## Context

The product is several services: a recorder, motion detection, a frame
broker, detection and a search index, besides the camera-management API. Users
sign in once through an OIDC provider. Administrators need to delegate
individual permissions to roles without code changes, and several records
(searches by appearance, AI events, footage) are about people.

## Decision

The camera-management API is the only service that authenticates users. It
validates Bearer tokens against the provider's keys and serves the browser
application. Internal services have no authentication of their own, bind to
loopback by default, and are reached through API proxies that apply
permission checks.

Machine callers present a shared internal key. Ingest routes meant only for
machines check that the caller is a service principal, so a user token cannot
assert detections, presence or occupancy.

Permissions are capabilities in an editable role policy. A route that can
honour a capability enforces it server-side; hiding a page is not treated as
authorisation. A capability that cannot be enforced server-side is marked
`ui_only` in the policy metadata, so the matrix does not promise a protection
that does not exist. Administrators, service principals and the development
principal hold every capability, so the policy cannot lock out administration.

## Alternatives

Authenticating in every service would duplicate token validation and key
distribution across processes. Gating features only in the browser would make
permissions cosmetic. Separate keys per internal caller, or mutual TLS, are
stronger than one shared key; the code describes them as later hardening, not
as implemented.

## Consequences

Internal service ports must not be exposed as an alternative API. Live media
served directly by the relay is not covered by these checks and must be
protected at the network layer. The shared internal key is a single high-value
secret: the API refuses to boot with shipped default secrets unless development
authentication is on, and rotation is scripted. Every new route needs an
explicit authorisation decision, which route-wiring tests check.

## Sources

- [Authentication](../../services/camera-mgmt/backend/security.py).
- [Capability policy](../../services/camera-mgmt/backend/services/policy.py).
- [Recorder proxy](../../services/camera-mgmt/backend/routers/nvr.py) and [live HLS proxy](../../services/camera-mgmt/backend/routers/hls.py).
- [Startup secret guard](../../services/camera-mgmt/backend/main.py).
- [Route authorisation wiring tests](../../services/camera-mgmt/tests/test_router_authz_wiring.py).
- [Hardening checklist](../../HARDENING.md).
