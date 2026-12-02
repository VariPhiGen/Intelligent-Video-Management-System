"""discovery — finding cameras on the network.

  scan_manager     run a network scan as one background job
  netscan          find candidate camera hosts on the LAN
  rtsp_verify      confirm an RTSP URL is actually playable, via ffprobe
  discovery_store  the camera-row queries routers/discovery.py needs

Import the modules themselves (`from backend.services.discovery import scan_manager`).
Nothing is re-exported here on purpose: tests patch module globals, and a name
copied into this package would keep the old module's globals and quietly
escape the patch.

The ONVIF probe a scan runs lives in `onvif/`.
"""
