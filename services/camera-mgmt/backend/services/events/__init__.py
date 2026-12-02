"""events — AI activity events and the analytics read from them.

  ai_events      the canonical AI activity event: ingest, storage and reads
  event_summary  full-filter event aggregates, independent of the page cursor
  entry_exit     tripwire crossings counted over time

Import the modules themselves (`from backend.services.events import ai_events`).
Nothing is re-exported here on purpose: tests patch module globals, and a name
copied into this package would keep the old module's globals and quietly
escape the patch.

Outgoing delivery to external systems is the separate `event_delivery`
package.
"""
