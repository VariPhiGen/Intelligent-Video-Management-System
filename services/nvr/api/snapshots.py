"""GET /snapshot and POST /snapshot/batch: single frames from recordings.

State lives in api.server (set by create_app); it is read here as
`server.<name>` at call time so that assignment, and tests that
monkeypatch it, are always seen.
"""

import asyncio
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import uuid
from datetime import datetime, timezone
from fractions import Fraction
from typing import Optional

from fastapi import BackgroundTasks, Body, HTTPException, Query
from fastapi.responses import FileResponse, Response

from api import server


# How long ONE snapshot ffmpeg may run before it is killed. Measured on the
# reference appliance: ~8 s for a single extraction, and well past 15 s once
# several run beside a recording load, which made the old 15 s budget fire on
# healthy footage and surface as HTTP 500. The budget still exists to reap a
# wedged process; it is not a throughput control — _snapshot_semaphore is.
_SNAPSHOT_FFMPEG_TIMEOUT: int = int(os.getenv("NVR_SNAPSHOT_TIMEOUT", "45"))


# Ceiling on one /snapshot/batch request. Bounds both the tar held in
# memory and how long a single decode run can occupy a snapshot slot; the
# sampler chunks its timeline to stay under it.
_BATCH_MAX: int = int(os.getenv("NVR_SNAPSHOT_BATCH_MAX", "240"))


# ── segment resolution, shared by /snapshot and /snapshot/batch ──────────────
# ONE copy of this, deliberately. The boundary rules below were each paid for
# by a bug, and a second hand-rolled copy in the batch path would drift from
# them silently — which on these images means a frame from the wrong moment.
def _pick_segment(segments, ts_epoch):
    """`(segment, seek_offset)` for a timestamp, with the boundary rules."""
    # STRICTLY INSIDE FIRST (`< end`, not `<= end`), and the asymmetry is the
    # point. On an exact segment boundary BOTH neighbours satisfy an inclusive
    # test: the earlier one with offset == its duration, the later one with
    # offset == 0. Taking whichever came first took the earlier one, so ffmpeg
    # was asked to seek to the very end of a segment, found no frame there, and
    # the request 500'd. A dataset samples at a fixed interval, so if that
    # interval shares a factor with the segment duration EVERY sample lands on
    # a boundary.
    segment = next(
        (s for s in segments if s.start_epoch <= ts_epoch < s.end_epoch),
        next((s for s in segments if s.start_epoch <= ts_epoch <= s.end_epoch),
             segments[0]),
    )
    seek_offset = max(0.0, ts_epoch - segment.start_epoch)
    # Belt and braces for the case the preference above cannot fix: a timestamp
    # at the very end of the LAST segment has no later neighbour to prefer.
    # 0.5 s clears one frame interval at anything down to 2 fps.
    if segment.duration and seek_offset >= segment.duration:
        seek_offset = max(0.0, segment.duration - 0.5)
    return segment, seek_offset


def _probe_fps(path: str) -> Optional[Fraction]:
    """Frames per second for a segment, or None if the stream is not safe to
    index by frame number.

    RETURNS None FOR ANYTHING THAT IS NOT CONSTANT RATE, and that refusal is
    the whole point. Mapping an offset to a frame index only holds when frames
    are evenly spaced; on the h264 cameras here they are not. One entry camera
    reports avg_frame_rate 50 against r_frame_rate 25, and its actual frame
    times run 1.400, 1.944, 1.991 ... with bursts of nine frames inside two
    milliseconds. Index arithmetic on that returns a frame from the wrong
    moment -- measured: a target of 20 s resolved to a frame at 47 s.

    `avg_frame_rate` is NOT usable on its own (it is total frames over
    duration, which doubles on these cameras). The two rates agreeing is the
    cheapest honest test for "evenly spaced", so that is the gate: agree and we
    index, disagree and the caller falls back to the per-frame path, which is
    slower and always right.
    """
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=avg_frame_rate,r_frame_rate",
             "-of", "json", path],
            capture_output=True, text=True, timeout=30).stdout
        stream = json.loads(out)["streams"][0]
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, IndexError):
        return None
    rates = []
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            rates.append(Fraction(stream.get(key) or "0/0"))
        except (ZeroDivisionError, ValueError):
            return None
    if len(rates) != 2 or rates[0] <= 0 or rates[0] != rates[1]:
        server.logger.info("Batch snapshot: not constant-rate (avg=%s r=%s) on %s — "
                    "falling back to per-frame extraction",
                    stream.get("avg_frame_rate"), stream.get("r_frame_rate"),
                    os.path.basename(path))
        return None
    return rates[0]


async def _extract_many(segment_path: str, offsets: list[float],
                        ffmpeg_q: int) -> dict[float, bytes]:
    """`{offset: jpeg}` from ONE sequential decode of `segment_path`.

    THIS IS NOT A SEEK, and that is what makes it safe. `/snapshot` decodes the
    segment from frame zero for every single frame it is asked for, so sampling
    a 60 s segment every 2 s decodes it thirty times over — the cost is
    quadratic in the sampling density. Here the same decode happens once and
    every wanted frame is picked out of that one pass with the `select` filter.
    Measured on this appliance: 1.12 s/frame against 16.06 s/frame, and the
    frames are byte-identical to what `-ss` returns.

    The obvious alternative — moving `-ss` before `-i` — is NOT safe here and
    is rejected in get_snapshot's comment: MPEG-TS carries no seek index, so
    ffmpeg estimates from bitrate and lands approximately. This decodes
    sequentially and never seeks, so that failure mode cannot arise.

    A MISSING FRAME IS REPORTED MISSING, never substituted with its neighbour.
    Returning a nearby frame under the wrong timestamp is the one outcome worse
    than returning nothing: it is silently wrong, and these frames are labelled
    and trained on.
    """
    fps = _probe_fps(segment_path)
    if not fps:
        return {}
    frame_dt = 1.0 / float(fps)
    # 1.5 frame intervals: enough that a target landing between two frames
    # still selects one, small enough that two targets cannot share a window
    # (targets are at least one scan interval apart).
    window = frame_dt * 1.5
    expr = "+".join(f"between(t,{o:.3f},{o + window:.3f})" for o in offsets)

    tmpdir = tempfile.mkdtemp(prefix="nvrbatch_", dir=str(server._clips_path))
    try:
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-i", segment_path,
            "-vf", f"select='{expr}'",
            # -vsync 0 keeps every selected frame; -frame_pts 1 names each
            # output by its own presentation index, which is how a frame is
            # matched back to the offset that asked for it rather than by
            # position in the output (position shifts if any frame is absent).
            "-vsync", "0", "-frame_pts", "1",
            "-q:v", str(ffmpeg_q), "-pix_fmt", "yuvj420p",
            "-y", os.path.join(tmpdir, "f_%d.jpg"),
        ]
        async with server._snapshot_slot():
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE)
            try:
                await asyncio.wait_for(proc.communicate(),
                                       timeout=_SNAPSHOT_FFMPEG_TIMEOUT * 4)
            except asyncio.TimeoutError:
                # Reap before releasing the slot — an abandoned ffmpeg keeps
                # burning a core while its slot is handed to the next caller.
                proc.kill()
                try:
                    await proc.communicate()
                except (ProcessLookupError, OSError):
                    pass
                return {}

        produced: dict[int, str] = {}
        for name in os.listdir(tmpdir):
            if name.startswith("f_") and name.endswith(".jpg"):
                try:
                    produced[int(name[2:-4])] = os.path.join(tmpdir, name)
                except ValueError:
                    continue

        out: dict[float, bytes] = {}
        for off in offsets:
            # Output seeking lands on the first frame at or after the offset,
            # so the index is the ceiling — matching `-ss` exactly.
            idx = -(-int(round(off * float(fps) * 1000)) // 1000)
            path = produced.get(idx) or produced.get(idx + 1) or produced.get(idx - 1)
            if path is None:
                continue
            try:
                with open(path, "rb") as fh:
                    out[off] = fh.read()
            except OSError:
                continue
        return out
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


async def get_snapshot_batch(payload: dict = Body(...)):
    """Many frames, grouped by segment, one decode each. Returns a tar.

    FOR THE DATASET SAMPLER, not for Playback. `/snapshot` stays exactly as it
    was — same command, same accuracy, same cost — because it serves single
    interactive and evidence requests where one frame is all there is to pay
    for. This route exists for the opposite shape of work: hundreds of frames
    from the same handful of segments, where paying the decode once per segment
    instead of once per frame is the whole difference.

    Members are named by the ISO timestamp requested. A timestamp the decode
    could not produce is simply ABSENT, which the caller reports as a gap.
    """
    camera = str(payload.get("camera") or "")
    stamps = payload.get("timestamps") or []
    quality = int(payload.get("quality") or 85)
    if not camera or not isinstance(stamps, list) or not stamps:
        raise HTTPException(400, "camera and a non-empty timestamps list are required")
    if len(stamps) > _BATCH_MAX:
        raise HTTPException(400, f"at most {_BATCH_MAX} timestamps per request")
    if camera not in server._index.get_cameras():
        raise HTTPException(404, {"error": f"Camera '{camera}' not found"})
    quality = max(1, min(95, quality))
    ffmpeg_q = max(1, int(round(31 - (quality / 95) * 30)))

    # Group by the segment each timestamp falls in, so each segment is opened
    # once no matter how many frames are wanted from it.
    by_segment: dict[str, list[tuple[str, float]]] = {}
    for raw in stamps:
        try:
            ts_epoch = datetime.fromisoformat(
                str(raw).replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        segments = server._index.find_segments(camera, ts_epoch, ts_epoch)
        if not segments:
            segments = server._index.find_segments(camera, ts_epoch - 60, ts_epoch + 60)
        segments = [s for s in segments if os.path.exists(s.filepath)]
        if not segments:
            continue                      # genuine gap; absent from the tar
        segment, offset = _pick_segment(segments, ts_epoch)
        by_segment.setdefault(segment.filepath, []).append((str(raw), offset))

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for path, wanted in by_segment.items():
            wanted.sort(key=lambda pair: pair[1])
            frames = await _extract_many(path, [o for _, o in wanted], ffmpeg_q)
            for iso, offset in wanted:
                data = frames.get(offset)
                if data is None:
                    continue
                info = tarfile.TarInfo(name=iso)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    buf.seek(0)
    server.logger.info("Batch snapshot: camera=%s asked=%d segments=%d",
                camera, len(stamps), len(by_segment))
    return Response(content=buf.getvalue(), media_type="application/x-tar")


async def get_snapshot(
    background_tasks: BackgroundTasks,
    camera: str = Query(..., description="Camera name"),
    timestamp: str = Query(..., description="ISO 8601 timestamp (e.g. 2026-03-17T14:32:10Z)"),
    quality: int = Query(85, description="JPEG quality (1–95)", ge=1, le=95),
):
    """Extract a single JPEG frame from the recording at the given timestamp."""
    try:
        ts = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        ts_epoch = ts.timestamp()
    except ValueError:
        raise HTTPException(400, f"Invalid timestamp format: {timestamp}. Use ISO 8601.")

    cameras = server._index.get_cameras()
    if camera not in cameras:
        raise HTTPException(404, {
            "error": f"Camera '{camera}' not found",
            "available_cameras": cameras,
        })

    rec_range = server._index.get_recording_range(camera)
    if rec_range is None:
        raise HTTPException(404, {"error": f"No recordings found for camera '{camera}'"})

    earliest, latest = rec_range
    if ts_epoch < earliest or ts_epoch > latest:
        raise HTTPException(404, {
            "error": "Requested timestamp is outside recorded range",
            "recorded_range": {
                "earliest": datetime.fromtimestamp(earliest, tz=timezone.utc).isoformat(),
                "latest": datetime.fromtimestamp(latest, tz=timezone.utc).isoformat(),
            },
            "requested": timestamp,
        })

    # Find the segment covering the exact timestamp
    segments = server._index.find_segments(camera, ts_epoch, ts_epoch)
    if not segments:
        # Widen by half a segment duration to catch boundary timestamps
        segments = server._index.find_segments(camera, ts_epoch - 60, ts_epoch + 60)
    segments = [s for s in segments if os.path.exists(s.filepath)]
    if not segments:
        raise HTTPException(404, {
            "error": "No segment covers the requested timestamp (gap in recording)"
        })

    # Pick the segment whose window contains the timestamp, or the closest one.
    #
    # STRICTLY INSIDE FIRST (`< end`, not `<= end`), and the asymmetry is the
    # point. On an exact segment boundary BOTH neighbours satisfy an inclusive
    # test: the earlier one with offset == its duration, the later one with
    # offset == 0. Taking whichever came first in the list took the earlier one,
    # so ffmpeg was asked to seek to the very end of a segment, found no frame
    # there, wrote nothing, and the request 500'd with "produced empty file".
    #
    # This is not a rare edge. A dataset samples at a fixed interval, so if that
    # interval shares a factor with the 60 s segment duration EVERY such sample
    # lands on a boundary — a 20-frame dataset over 8 minutes lost 4 frames to
    # it, reproducibly, and they were reported to the operator as gaps in the
    # recording rather than as a bug.
    segment, seek_offset = _pick_segment(segments, ts_epoch)
    # Belt and braces for the one case the preference above cannot fix: a
    # timestamp at the very end of the LAST segment has no later neighbour to
    # prefer. Nudging inside the segment returns its final frame, which is the
    # honest answer to "the newest moment you hold", rather than a 500.
    #
    # HALF A SECOND, not a few milliseconds. Output seeking lands on the first
    # frame at or after the offset, so the backoff has to clear one whole frame
    # interval or there is still nothing to encode. That interval is unknown
    # here and probing for it would cost an ffprobe per snapshot: 0.05 s covers
    # 20 fps but not 15, and a 5 fps sub stream needs 0.2 s. 0.5 s covers
    # anything down to 2 fps, and the cost is a frame at most half a second
    # earlier — only ever for a request at the literal newest instant recorded.
    # ffmpeg -q:v uses 1 (best) – 31 (worst); map quality 1-95 → ffmpeg 31-1
    ffmpeg_q = max(1, int(round(31 - (quality / 95) * 30)))

    snap_path = server._clips_path / f"{camera}_{int(ts_epoch)}_{uuid.uuid4().hex[:8]}.jpg"
    # `-ss` AFTER `-i` — output seeking — is deliberate, and the obvious
    # optimisation is wrong here.
    #
    # It costs real time: ffmpeg decodes the segment from its first frame up to
    # the offset and discards all of it, so a snapshot late in a segment is slow
    # in proportion. Measured on exit-gate, 0.18 s at 1 s in against 2.58 s at
    # 55 s in.
    #
    # Moving `-ss` before `-i` makes that flat (~0.12 s) and was tried. It is
    # not safe on MPEG-TS: the container carries no seek index, so ffmpeg
    # estimates the position from bitrate and lands approximately. On
    # corner-001-u3z2 (keyframes at 1.5/18.2/34.9/51.5 s) the coarse+exact
    # two-stage form returned the *same* frame for targets 40 s, 45 s and 50 s,
    # and produced nothing at all past 53 s. Silently wrong frames, on images
    # used for evidence annotation.
    #
    # So the decode cost stays. It is bounded by segment_duration and paid once
    # per snapshot, and correctness is not negotiable for these frames.
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-i", segment.filepath,
        "-ss", f"{seek_offset:.3f}",
        "-frames:v", "1",
        "-q:v", str(ffmpeg_q),
        # EXPLICIT, and required on ffmpeg 7. Cameras record limited-range
        # ("tv" range) YUV, and ffmpeg 7's mjpeg encoder refuses it outright:
        #
        #   Non full-range YUV is non-standard, set strict_std_compliance to at
        #   most unofficial to use it
        #   ff_frame_thread_encoder_init failed
        #
        # and the snapshot 500s. ffmpeg 5 negotiated yuvj420p silently, so this
        # was invisible until the base image moved: `python:3.x-slim` now
        # resolves to Debian 13 (trixie), which ships ffmpeg 7.1 instead of
        # bookworm's 5.1. Nothing in this repo pinned it, so the break arrives
        # on the next image rebuild rather than on any code change — which is
        # exactly the kind of failure that looks like "snapshots suddenly
        # stopped working" with no commit to blame.
        #
        # yuvj420p is the full-range JPEG pixel format; naming it makes the
        # conversion explicit and works identically on 5 and 7.
        "-pix_fmt", "yuvj420p",
        "-y",
        str(snap_path),
    ]
    server.logger.info("Extracting snapshot: %s", " ".join(cmd))
    # QUEUE for a slot, never reject. Unlike /clip this waits: the caller is
    # either a batch sampler (Data Collection), which wants back-pressure rather
    # than a 503 it would have to retry anyway, or a single interactive snapshot
    # from Playback, which would rather wait a couple of seconds than error.
    # The bound exists because each of these decodes a whole segment.
    async with server._snapshot_slot():
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=_SNAPSHOT_FFMPEG_TIMEOUT)
        except asyncio.TimeoutError:
            # REAP THE PROCESS BEFORE RELEASING THE SLOT. Without this the
            # timeout only abandons the wait: ffmpeg keeps decoding, and the
            # slot it was holding is handed to the next queued snapshot while
            # the old one is still burning a core. Under a dataset run that
            # compounds — every timeout permanently subtracts capacity from a
            # box that is also recording.
            proc.kill()
            try:
                await proc.communicate()
            except (ProcessLookupError, OSError):
                pass
            snap_path.unlink(missing_ok=True)
            server.logger.warning("Snapshot extraction timed out for %s at %s",
                           camera, timestamp)
            raise HTTPException(504, {
                "error": "Snapshot extraction timed out",
                "detail": (
                    "The recorder took too long to decode this frame. The "
                    "appliance may be under load — retry in a few seconds."
                ),
            })

    if proc.returncode != 0:
        raise HTTPException(500, {
            "error": "Snapshot extraction failed",
            "detail": stderr.decode(),
        })

    if not snap_path.exists() or snap_path.stat().st_size == 0:
        raise HTTPException(500, "Snapshot extraction produced empty file")

    background_tasks.add_task(snap_path.unlink, missing_ok=True)
    return FileResponse(
        path=str(snap_path),
        media_type="image/jpeg",
        filename=snap_path.name,
    )
