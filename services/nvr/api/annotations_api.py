"""Operator annotations: save, list, delete, image.

State lives in api.server (set by create_app); it is read here as
`server.<name>` at call time so that assignment, and tests that
monkeypatch it, are always seen.
"""

import json
import re
import uuid
from datetime import datetime, timezone

from fastapi import File, Form, HTTPException, UploadFile
from fastapi.responses import Response

from api import server


# Cap annotation upload size. Annotations are full-frame JPEGs at source
# resolution (typically 0.3–0.8 MB at 1080p, q=92). 10 MB is generous and
# also defends against accidental wrong-file uploads.
_MAX_ANNOTATION_BYTES = 10 * 1024 * 1024


_ANNOTATION_ALLOWED_MIME = {"image/jpeg", "image/jpg"}


async def save_annotation(
    camera: str = Form(..., description="Camera name (must already be configured)"),
    timestamp: str = Form(..., description="ISO 8601 wall-clock time of the frame"),
    bbox_x: float = Form(..., ge=0, description="Left edge of bbox in source-video pixels"),
    bbox_y: float = Form(..., ge=0, description="Top edge of bbox in source-video pixels"),
    bbox_w: float = Form(..., gt=0, description="Width of bbox in source-video pixels"),
    bbox_h: float = Form(..., gt=0, description="Height of bbox in source-video pixels"),
    class_key: str = Form(..., max_length=64,
                          description="Label class key, validated upstream"),
    frame_width: int = Form(..., gt=0, description="Source frame width in pixels"),
    frame_height: int = Form(..., gt=0, description="Source frame height in pixels"),
    image: UploadFile = File(..., description="Full-frame JPEG at source resolution"),
):
    """Save a user-drawn bounding-box annotation along with the source frame.

    Storage layout:
      {storage_path}/annotations/{camera}/{ts_epoch}_{uuid}.jpg
      {storage_path}/annotations/{camera}/{ts_epoch}_{uuid}.json

    The JSON sidecar carries the bbox (in *source* pixel coordinates, not
    display pixels) plus the frame dimensions and timestamp — exactly the
    inputs an offline Re-ID / search indexer needs. Keeping the image as a
    full frame (not a pre-cropped patch) lets a future indexer re-crop or
    re-process at higher quality without losing context.
    """
    server._validate_camera_name(camera)

    if server._annotations_path is None or server._index is None:
        raise HTTPException(500, "Annotation storage is not configured")

    # Camera must be known to the system. We accept any configured camera,
    # not just ones with indexed segments — annotations may be saved for a
    # camera that just came online and hasn't completed a segment yet.
    known_cameras = set(server._index.get_cameras())
    if server._engine is not None:
        known_cameras.update(server._engine._workers.keys())
    if camera not in known_cameras:
        raise HTTPException(404, {
            "error": f"Camera '{camera}' not found",
            "available_cameras": sorted(known_cameras),
        })

    # Timestamp parsing
    try:
        ts = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        ts_epoch = ts.timestamp()
    except ValueError:
        raise HTTPException(400, f"Invalid timestamp format: {timestamp}. Use ISO 8601.")

    # Bbox must lie within the declared frame. We allow sub-pixel floats so
    # the UI doesn't have to round, but the saved metadata is rounded to
    # int pixel coordinates (what every CV library expects).
    if bbox_x + bbox_w > frame_width + 0.5 or bbox_y + bbox_h > frame_height + 0.5:
        raise HTTPException(400, {
            "error": "Bbox extends outside frame bounds",
            "bbox": {"x": bbox_x, "y": bbox_y, "w": bbox_w, "h": bbox_h},
            "frame": {"width": frame_width, "height": frame_height},
        })

    # Image type guard. We don't sniff magic bytes here — the front-end
    # always uploads a freshly encoded JPEG via canvas.toBlob, and the size
    # cap (below) bounds the worst case if the header is wrong.
    if image.content_type not in _ANNOTATION_ALLOWED_MIME:
        raise HTTPException(415, {
            "error": "Unsupported image type",
            "got": image.content_type,
            "allowed": sorted(_ANNOTATION_ALLOWED_MIME),
        })

    # Read with size cap. Reading-then-checking is fine for 10 MB; for much
    # larger caps you'd want a streaming guard.
    image_bytes = await image.read()
    if len(image_bytes) == 0:
        raise HTTPException(400, "Image upload was empty")
    if len(image_bytes) > _MAX_ANNOTATION_BYTES:
        raise HTTPException(413, {
            "error": "Image too large",
            "size_bytes": len(image_bytes),
            "max_bytes": _MAX_ANNOTATION_BYTES,
        })

    # Persist. mkdir per-camera once on first write per camera.
    cam_dir = server._annotations_path / camera
    cam_dir.mkdir(parents=True, exist_ok=True)

    annotation_id = uuid.uuid4().hex
    base_name = f"{int(ts_epoch)}_{annotation_id}"
    image_path = cam_dir / f"{base_name}.jpg"
    meta_path  = cam_dir / f"{base_name}.json"

    # Atomic-ish write: write to a tmp sibling and rename, so a partial
    # write can't be picked up as a complete annotation by a future indexer.
    tmp_image = image_path.with_suffix(".jpg.tmp")
    tmp_meta  = meta_path.with_suffix(".json.tmp")

    try:
        tmp_image.write_bytes(image_bytes)
        metadata = {
            "id": annotation_id,
            "camera": camera,
            # The NVR does not own the taxonomy and must not pretend to:
            # camera-mgmt validates the key before forwarding. Recorded
            # faithfully here because the sidecar is what rebuilds a lost row.
            "class_key": class_key,
            "timestamp": timestamp,
            "timestamp_epoch": ts_epoch,
            "bbox": {
                "x": round(bbox_x, 2),
                "y": round(bbox_y, 2),
                "width":  round(bbox_w, 2),
                "height": round(bbox_h, 2),
            },
            "frame": {"width": frame_width, "height": frame_height},
            "image_path": str(image_path),
            "image_bytes": len(image_bytes),
            "created_at": datetime.now(tz=timezone.utc).isoformat(),
        }
        tmp_meta.write_text(json.dumps(metadata, indent=2))
        tmp_image.rename(image_path)
        tmp_meta.rename(meta_path)
    except OSError:
        for p in (tmp_image, tmp_meta, image_path, meta_path):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        server.logger.exception("Failed to persist annotation for camera '%s'", camera)
        raise HTTPException(500, "Failed to save annotation to disk")

    server.logger.info(
        "Annotation saved: camera=%s ts=%s bbox=(%.0f,%.0f,%.0fx%.0f) id=%s",
        camera, timestamp, bbox_x, bbox_y, bbox_w, bbox_h, annotation_id,
    )
    return metadata


# An annotation id is the uuid4().hex save_annotation minted. Matching the whole
# shape is a stronger guarantee than stripping "..": a name that is not this
# shape is not one of ours, whatever it is.
_ANNOTATION_ID = re.compile(r"^[0-9a-f]{32}$")


async def delete_annotation(annotation_id: str) -> dict:
    """Remove one annotation's image and sidecar.

    Idempotent on purpose. camera-mgmt drives deletion (it owns `expires_at`)
    and retries a failed pass, so "already gone" must not be an error — a retry
    that 404s would strand the row the sweep is trying to clear.
    """
    if server._annotations_path is None:
        raise HTTPException(500, "Annotation storage is not configured")
    if not _ANNOTATION_ID.match(annotation_id):
        raise HTTPException(422, "Malformed annotation id")

    deleted = False
    for sidecar in server._annotations_path.glob(f"*/*_{annotation_id}.json"):
        for path in (sidecar.with_suffix(".jpg"), sidecar):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                server.logger.exception("Failed to delete %s", path)
                raise HTTPException(500, "Failed to delete annotation")
        deleted = True
    return {"deleted": deleted}


async def list_annotations(camera: str | None = None,
                           since: float | None = None) -> dict:
    """Every sidecar, optionally filtered by camera and capture time.

    This is what camera-mgmt's adoption pass reads to find files whose index
    row never landed. The sidecars come back as written — reshaping them here
    would defeat the point of keeping them as a recovery log.

    An unreadable sidecar is skipped, not fatal: one corrupt file must not stop
    the adoption pass recovering every other orphan on the volume.
    """
    if server._annotations_path is None:
        raise HTTPException(500, "Annotation storage is not configured")
    if camera is not None:
        server._validate_camera_name(camera)

    root = server._annotations_path / camera if camera else server._annotations_path
    pattern = "*.json" if camera else "*/*.json"
    out: list[dict] = []
    for sidecar in sorted(root.glob(pattern)):
        try:
            meta = json.loads(sidecar.read_text())
        except (OSError, ValueError):
            server.logger.warning("Unreadable annotation sidecar: %s", sidecar)
            continue
        if since is not None and float(meta.get("timestamp_epoch", 0)) < since:
            continue
        out.append(meta)
    return {"annotations": out}


async def annotation_image(annotation_id: str) -> Response:
    """The stored frame. 404 once it has been swept or erased."""
    if server._annotations_path is None:
        raise HTTPException(500, "Annotation storage is not configured")
    if not _ANNOTATION_ID.match(annotation_id):
        raise HTTPException(422, "Malformed annotation id")
    for image in server._annotations_path.glob(f"*/*_{annotation_id}.jpg"):
        return Response(content=image.read_bytes(), media_type="image/jpeg")
    raise HTTPException(404, "No such annotation")
