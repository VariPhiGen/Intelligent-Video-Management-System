# 0003: Discover optional extensions by presence

Status: accepted — retrospective record of implemented behavior.
Recorded: 2026-11-22. Original approval date is not established by this record.

## Context

Core and optional packages ship in different distributions. Imports of absent optional packages would prevent the core application from starting or building.

## Decision

Backend extensions are discovered by package presence and register through a common seam. Extensions may own migration chains with separate version tables. Frontend manifests are discovered with import.meta.glob at build time. Core code must not import an optional extension by name.

## Alternatives

A hard-coded extension registry requires synchronized edits for every distribution. Runtime flags alone leave absent imports and optional frontend bundles in the core build.

## Consequences

The stripped distribution must compile, migrate, test and build without optional packages. Extension model ownership must remain visible to migration tooling when present, avoiding accidental drops or changes in the wrong chain. Discovery is packaging, not authorization: routes still enforce capabilities.

## Sources

- [Backend discovery](../../services/camera-mgmt/backend/extensions/__init__.py).
- [Migration entry point](../../services/camera-mgmt/backend/migrate.py).
- [Frontend discovery](../../frontend-react/src/extensions/index.tsx).
