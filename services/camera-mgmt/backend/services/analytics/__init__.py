"""analytics — the VMS side of AI: keeping each analytics engine in step with
the camera registry.

  detection_engine   which engine does a camera's AI: CPU analytics or DeepStream
  analytics_client   camera registry → CPU analytics service sync
  deepstream_client  camera registry → DeepStream pipeline, over HTTP
  deepstream         the DeepStream pipeline adapter
  activity_catalog   the Activity Type catalog, following the CPU activity registry
  frames_client      camera registry → frame-broker sync
  motion_client      camera registry → motion-service sync

Import the modules themselves
(`from backend.services.analytics import detection_engine`).
Nothing is re-exported here on purpose: tests patch module globals, and a name
copied into this package would keep the old module's globals and quietly
escape the patch.

The pipelines, their models and the config files they write belong to their
own services; these modules only call those services' APIs.
`ptz_views` and `deepstream_client` import each other inside functions; keep
those imports local.
"""
