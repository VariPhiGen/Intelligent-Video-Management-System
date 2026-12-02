"""datasets — Data Collection: sampling training stills from recordings.

  dataset_build   plan the timestamps and fetch the frames from the NVR
  dataset_store   the Dataset, Camera and PtzPreset reads the router needs
  dataset_frames  erase a camera's frames inside an erasure window

Import the modules themselves (`from backend.services.datasets import
dataset_build`). Nothing is re-exported here on purpose: tests patch module
globals, and a name copied into this package would keep the old module's
globals and quietly escape the patch.

`ptz_dataset` (PTZ preset intervals) and `s3_upload` (shared with other
exports) stay in services/ for now.
"""
