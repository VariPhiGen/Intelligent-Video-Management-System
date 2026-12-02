"""Recording-camera administration: list, add, remove, retention, groom, erasure.

State lives in api.server (set by create_app); it is read here as
`server.<name>` at call time so that assignment, and tests that
monkeypatch it, are always seen.
"""

import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException, Query

from api import server


async def list_cameras():
    """List all cameras with recording status.

    The set is the UNION of the segment index and the RUNNING RECORDERS, and
    the union is the point. Built from the index alone, a camera that was just
    added did not appear until its first segment closed and was indexed —
    60-90 s during which the recorder was demonstrably writing it to disk while
    this endpoint said the NVR had no such camera.

    That is not cosmetic: camera-mgmt's reconcile treats "absent from this
    list" as "needs adding" and re-POSTs every cycle, getting 409 each time and
    logging `nvr.sync.add.ok` — so the loop could not converge, and a genuine
    add failure was indistinguishable from a camera that simply had not been
    indexed yet.
    """
    engine_status = server._engine.get_status() if server._engine else {}
    recording_now = set(server._engine._workers) if server._engine else set()
    cameras = sorted(set(server._index.get_cameras()) | recording_now)
    result = []
    for cam in cameras:
        rec_range = server._index.get_recording_range(cam)
        info = {"name": cam}
        if server._engine and cam in server._engine._workers:
            info["rtsp_url"] = server._engine._workers[cam].rtsp_url
        if rec_range:
            info["earliest"] = datetime.fromtimestamp(
                rec_range[0], tz=timezone.utc).isoformat()
            info["latest"] = datetime.fromtimestamp(
                rec_range[1], tz=timezone.utc).isoformat()
            info["storage_bytes"] = server._index.total_size(cam)
        cam_status = engine_status.get(cam)
        if cam_status is not None:
            info["recording"] = bool(cam_status.get("alive"))
            info["last_indexed_at"] = server._epoch_to_iso(
                cam_status.get("last_indexed_at")
            )
            info["index_lag_seconds"] = cam_status.get("index_lag_seconds")
            info["segments_indexed"] = cam_status.get("segments_indexed")
            info["current_backoff_seconds"] = cam_status.get("current_backoff")
        result.append(info)
    return {"cameras": result}


async def get_camera_range(camera: str):
    """Get the available recording time range for a specific camera."""
    rec_range = server._index.get_recording_range(camera)
    if rec_range is None:
        raise HTTPException(404, f"No recordings for camera '{camera}'")
    return {
        "camera": camera,
        "earliest": datetime.fromtimestamp(rec_range[0], tz=timezone.utc).isoformat(),
        "latest": datetime.fromtimestamp(rec_range[1], tz=timezone.utc).isoformat(),
        "storage_bytes": server._index.total_size(camera),
    }


async def add_camera(camera: str, rtsp_url: str = Query(...),
                     retention_minutes: int | None = Query(None, ge=1, le=3650 * 1440),
                     retention_days: int | None = Query(None, ge=1, le=3650),
                     masks: str = Query("", description="Privacy masks: JSON list of normalized polygons"),
                     groom_after_days: int | None = Query(None, ge=0, le=3650)):
    """Add a new camera at runtime. With ``masks`` the worker burns the
    polygons into every recorded segment (overlay + re-encode).

    Retention is MINUTES. ``retention_days`` is the deprecated spelling of the
    same field, converted here and never stored — kept so a caller written
    against the day-based API still works. Neither given means the appliance
    default, which is resolved by the retention manager rather than guessed at
    30 here: this endpoint's old ``retention_days: int = Query(30)`` hard-coded
    a default that the appliance may not share, so a camera added without the
    parameter got 30 days whatever cameras.yaml said.

    ``groom_after_days`` overrides the appliance groom default: omit to inherit
    it, 0 to never groom this camera, >0 for a threshold in days. 0 was rejected
    outright (``ge=1``), which left "never groom" unsayable — so a sub track,
    which must not be groomed, silently inherited the default and was rewritten
    keyframe-only."""
    server._validate_camera_name(camera)
    if server._engine is None:
        raise HTTPException(500, "Recording engine not available")
    minutes = server._retention_minutes_param(retention_minutes, retention_days)
    from recorder.masking import parse_masks
    try:
        server._engine.add_camera(camera, rtsp_url, minutes,
                           masks=parse_masks(masks),
                           groom_after_days=groom_after_days)
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {"status": "ok", "camera": camera}


async def invalidate_codec_cache(camera: str):
    """Drop a recording name's cached codec/resolution, so the next playlist
    re-probes it.

    Called by camera-mgmt whenever it changes what a recording name is actually
    carrying — a sub track re-resolved onto a different profile, most of all.
    That swap keeps the recording name and changes the codec underneath it, and
    a cached H.264 answer then serves raw HEVC through the stream-copy path: the
    player goes black with nothing logged anywhere. Idempotent; a name that was
    never cached is a 200, because "there is nothing stale here" is the outcome
    the caller wanted.
    """
    server._validate_camera_name(camera)
    existed = server._codec_cache.pop(camera, None) is not None
    server.logger.info("codec cache invalidated for '%s' (had entry: %s)", camera, existed)
    return {"status": "ok", "camera": camera, "had_entry": existed}


async def set_camera_retention(
        camera: str,
        retention_minutes: int | None = Query(None, ge=1, le=3650 * 1440),
        retention_days: int | None = Query(None, ge=1, le=3650)):
    """Update a camera's retention in place — no worker restart, no 409 for an
    already-recording camera (unlike POST /cameras/{camera}).

    MINUTES is the canonical unit; ``retention_days`` is the deprecated
    spelling and is converted here. Exactly one of the two must be given.

    Shortening a camera to a minute-scale period also speeds the sweep up: the
    retention loop re-reads its cadence from the live map after every pass, so
    the new policy starts being enforced on a matching clock rather than at the
    next hour."""
    server._validate_camera_name(camera)
    if server._engine is None:
        raise HTTPException(500, "Recording engine not available")
    minutes = server._retention_minutes_param(retention_minutes, retention_days)
    if minutes is None:
        raise HTTPException(422, "retention_minutes (or retention_days) is required")
    server._engine.set_retention(camera, minutes)
    return {"status": "ok", "camera": camera, "retention_minutes": minutes}


async def set_camera_groom(camera: str,
                           groom_after_days: int | None = Query(None, ge=0, le=3650)):
    """Update a camera's groom-after override in place. No worker restart.

    Omit the parameter to clear the override back to the appliance default; 0
    means never groom this camera; >0 is a threshold in days. Omission is what
    clears, because 0 has to stay available to say "never" — see
    RecordingEngine.set_groom_after."""
    server._validate_camera_name(camera)
    if server._engine is None:
        raise HTTPException(500, "Recording engine not available")
    server._engine.set_groom_after(camera, groom_after_days)
    return {"status": "ok", "camera": camera,
            "groom_after_days": groom_after_days,
            "policy": ("default" if groom_after_days is None
                       else "never" if groom_after_days == 0 else "days")}


async def remove_camera(camera: str):
    """Stop recording and remove a camera."""
    server._validate_camera_name(camera)
    if server._engine is None:
        raise HTTPException(500, "Recording engine not available")
    try:
        server._engine.remove_camera(camera)
    except ValueError as e:
        raise HTTPException(404, str(e))
    if server._hls_cache is not None:
        server._hls_cache.purge_camera(camera)
    return {"status": "ok", "camera": camera}


async def purge_recordings(camera: str):
    """Permanently delete ALL recorded footage for a camera.

    Removes every indexed segment (files + index rows). The camera itself is
    untouched — if a worker is still recording, new segments keep arriving
    from now on. Intended for decommissioned cameras whose footage should not
    wait out retention. Irreversible.
    """
    server._validate_camera_name(camera)
    if server._index is None:
        raise HTTPException(500, "Index not available")
    # "Everything before now+1h" == the camera's entire indexed history.
    paths = server._index.delete_before(camera, time.time() + 3600)
    if not paths:
        raise HTTPException(404, f"No recordings for camera '{camera}'")
    deleted = 0
    freed = 0
    cam_dir: Path | None = None
    for p in paths:
        f = Path(p)
        cam_dir = cam_dir or f.parent
        try:
            freed += f.stat().st_size if f.is_file() else 0
            f.unlink(missing_ok=True)
            deleted += 1
        except OSError as e:
            server.logger.warning("purge: could not delete %s: %s", p, e)
    # Tidy the (now likely empty) camera directory if nothing is recording
    # into it — leave it alone when the segment list or fresh files remain.
    if cam_dir and cam_dir.is_dir():
        try:
            leftovers = [x for x in cam_dir.iterdir() if x.suffix == ".ts"]
            if not leftovers:
                for x in cam_dir.iterdir():
                    if x.name == "segments.csv":
                        x.unlink(missing_ok=True)
                if not any(cam_dir.iterdir()):
                    cam_dir.rmdir()
        except OSError:
            pass
    # The HLS routes already refuse artifacts whose index row is gone, so
    # this is about reclaiming the space now rather than at the next sweep.
    if server._hls_cache is not None:
        freed += server._hls_cache.purge_camera(camera)
    server.logger.info("purge: camera %s — deleted %d segment(s), freed %.2f GB",
                camera, deleted, freed / (1024 ** 3))
    return {"status": "ok", "camera": camera,
            "segments_deleted": deleted, "bytes_freed": freed}


async def erase_recordings_range(
    camera: str,
    from_ts: str = Query(..., alias="from", description="ISO 8601 window start"),
    to_ts: str = Query(..., alias="to", description="ISO 8601 window end"),
):
    """Permanently delete segments that lie FULLY inside [from, to].

    DPDP data-principal erasure (DSR fulfilment). Deliberately narrow: one
    explicit camera + time window per call, no wildcards. Segments that only
    partially overlap the window are preserved and reported back so the
    operator can widen the request instead of us silently over-deleting
    footage that extends outside the erasure scope. Returns the deleted
    segment list so the caller (camera-mgmt) can embed it in the
    evidence.erased audit payload. Irreversible.
    """
    server._validate_camera_name(camera)
    if server._index is None:
        raise HTTPException(500, "Index not available")
    try:
        from_epoch = datetime.fromisoformat(from_ts.replace("Z", "+00:00")).timestamp()
        to_epoch = datetime.fromisoformat(to_ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        raise HTTPException(400, f"Invalid timestamp format: use ISO 8601 (got from={from_ts!r} to={to_ts!r})")
    if from_epoch >= to_epoch:
        raise HTTPException(400, "'from' must be earlier than 'to'")
    if camera not in server._index.get_cameras():
        raise HTTPException(404, {
            "error": f"Camera '{camera}' not found",
            "available_cameras": server._index.get_cameras(),
        })

    def _iso(epoch: float) -> str:
        return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()

    rows = server._index.select_overlapping(camera, from_epoch, to_epoch)
    inside = [r for r in rows
              if r[1] >= from_epoch and (r[1] + r[2]) <= to_epoch]
    partial = [r for r in rows
               if not (r[1] >= from_epoch and (r[1] + r[2]) <= to_epoch)]

    # Unlink first, then drop only the rows whose unlink succeeded — same
    # DB↔FS fault ordering as the retention size cap.
    deleted_ids: list[int] = []
    deleted_segments: list[dict] = []
    bytes_freed = 0
    for seg_id, start, duration, path, size in inside:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError as e:
            server.logger.warning("erase: could not delete %s: %s", path, e)
            continue
        deleted_ids.append(seg_id)
        bytes_freed += size
        deleted_segments.append({
            "filepath": path,
            "start": _iso(start),
            "end": _iso(start + duration),
            "bytes": size,
        })
    server._index.delete_by_ids(deleted_ids)

    server.logger.info("erase: camera %s [%s → %s] — deleted %d segment(s), "
                "preserved %d boundary overlap(s), freed %.2f GB",
                camera, from_ts, to_ts, len(deleted_segments), len(partial),
                bytes_freed / (1024 ** 3))
    return {
        "status": "ok",
        "camera": camera,
        "from": from_ts,
        "to": to_ts,
        "segments_deleted": len(deleted_segments),
        "bytes_freed": bytes_freed,
        "deleted": deleted_segments,
        "skipped_partial_overlap": [
            {"filepath": p, "start": _iso(s), "end": _iso(s + d)}
            for _, s, d, p, _sz in partial
        ],
    }
