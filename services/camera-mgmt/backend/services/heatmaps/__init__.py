"""heatmaps — heat sessions and the 5-minute heat arrays behind them.

  heatmaps        heat sessions and their pictures: ingest, reads, the runtime switch
  heatmap_chunks  5-minute heat arrays: ingest, and the heatmap of any time range

Import the modules themselves (`from backend.services.heatmaps import heatmaps`).
Nothing is re-exported here on purpose: tests patch module globals, and a name
copied into this package would keep the old module's globals and quietly
escape the patch.

`homography` (camera-to-map registration) and `people_distribution` (zone
occupancy) stay in services/.
"""
