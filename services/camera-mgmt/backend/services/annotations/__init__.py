"""annotations — the labelled-still index kept beside the NVR's files.

  annotation_store    reconcile the index with the NVR: adopt orphans, purge
                      expired stills, erase a camera's stills in a time range
  annotation_queries  the row reads and lookups routers/annotations.py needs
  annotation_export   build the COCO export of the index

Import the modules themselves (`from backend.services.annotations import
annotation_store`). Nothing is re-exported here on purpose: tests patch module
globals, and a name copied into this package would keep the old module's
globals and quietly escape the patch.

`annotation_delivery` stays in services/: despite its name it is the shared
webhook-delivery helper that event_delivery, qa_sink and the event-integrations
router use, not annotation code.
"""
