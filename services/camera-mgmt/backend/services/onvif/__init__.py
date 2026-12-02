"""onvif — the ONVIF protocol layer: talking SOAP to a camera.

  onvif_probe           interrogate a single host
  onvif_media           read and change stream settings
  onvif_device          imaging, OSD and maintenance controls
  onvif_ptz             pan / tilt / zoom over the PTZ service (ver20)
  onvif_wsdl_transport  resolve the vendored schema bundle offline

Import the modules themselves (`from backend.services.onvif import onvif_probe`).
Nothing is re-exported here on purpose: tests patch module globals, and a name
copied into this package would keep the old module's globals and quietly
escape the patch.

What VMS does with PTZ (who may move a camera, tracking, presets) is in
`ptz/`; `onvif_ptz` is only the protocol.
"""
