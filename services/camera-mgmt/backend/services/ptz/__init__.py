"""ptz — PTZ behaviour built on the ONVIF protocol layer.

  ptz_control       who may move a camera, who holds it, and what stops a move
  ptz_track         where each camera is pointing, and who moved it where
  ptz_calibrate     click-to-centre and drag-to-zoom that land where clicked
  ptz_presets       VMS's record of each camera's presets
  ptz_views         per-preset AI: each preset is a fixed-camera view
  ptz_view_changes  a preset's zones follow its view when the preset changes
  ptz_dataset       dataset sampling only while the camera was at chosen presets
  ptz_store         the queries routers/ptz.py needs

Import the modules themselves (`from backend.services.ptz import ptz_control`).
Nothing is re-exported here on purpose: tests patch module globals, and a name
copied into this package would keep the old module's globals and quietly
escape the patch.

The SOAP calls are in `onvif/onvif_ptz`.
"""
