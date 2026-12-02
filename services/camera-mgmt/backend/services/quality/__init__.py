"""quality — the Quality page: reviewing labels and AI events, and where the
decisions go.

  quality_review   manual labels and AI events checked in VMS
  quality_outputs  what a review decision sends, and how it went
  qa_sink          publish operator-drawn annotations to an external QA queue
  image_label      burn an annotation's box onto a copy of its frame

Import the modules themselves (`from backend.services.quality import quality_review`).
Nothing is re-exported here on purpose: tests patch module globals, and a name
copied into this package would keep the old module's globals and quietly
escape the patch.

The annotation index itself is the `annotations` package.
"""
