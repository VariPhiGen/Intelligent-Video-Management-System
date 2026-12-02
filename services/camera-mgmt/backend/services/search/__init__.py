"""search — Smart Search: the index client, its camera sync and result scope.

  smartsearch_client  thin client for the CLIP index service
  smartsearch_sync    camera registry → Smart Search index sync
  search_scope        which index hits this VMS is allowed to return

Import the modules themselves
(`from backend.services.search import smartsearch_client`).
Nothing is re-exported here on purpose: tests patch module globals, and a name
copied into this package would keep the old module's globals and quietly
escape the patch.

The `search_assistant` and `search_planner` packages stay beside this one.
"""
