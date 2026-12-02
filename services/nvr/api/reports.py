"""GET /coverage and GET /report/uptime.

State lives in api.server (set by create_app); it is read here as
`server.<name>` at call time so that assignment, and tests that
monkeypatch it, are always seen.
"""

import time
from datetime import datetime, timezone

from fastapi import HTTPException, Query
from fastapi.responses import Response

from api import server


async def coverage(
    camera: str = Query(..., description="Camera name"),
    from_: str = Query(..., alias="from",
                       description="ISO 8601 window start"),
    to: str = Query(..., description="ISO 8601 window end"),
    min_gap_seconds: float = Query(
        2.0, ge=0.0, le=60.0,
        description="Segments closer than this are merged; sub-second ffmpeg "
                    "boundary jitter shouldn't show as a gap.",
    ),
):
    """Return recording gaps for a camera within [from, to].

    Gaps are restricted to the intersection of the requested window with the
    camera's actual recorded range — periods before the camera ever recorded
    or beyond its latest segment are not 'gaps', just unrecorded territory.
    """
    try:
        from_epoch = datetime.fromisoformat(
            from_.replace("Z", "+00:00")).timestamp()
        to_epoch = datetime.fromisoformat(
            to.replace("Z", "+00:00")).timestamp()
    except ValueError:
        raise HTTPException(400, "Invalid timestamp format. Use ISO 8601.")
    if to_epoch <= from_epoch:
        raise HTTPException(400, "'to' must be later than 'from'")

    if camera not in server._index.get_cameras():
        raise HTTPException(404, {
            "error": f"Camera '{camera}' not found",
        })

    rec_range = server._index.get_recording_range(camera)
    if rec_range is None:
        return {
            "camera": camera, "from": from_, "to": to,
            "earliest": None, "latest": None,
            "segment_count": 0, "gaps": [],
        }
    earliest, latest = rec_range

    segs = server._index.find_segments(camera, from_epoch, to_epoch)
    merged = _merge_segments(segs, from_epoch, to_epoch, min_gap_seconds)

    # Gap window: from camera's earliest up to "now" if the engine still
    # considers this camera live (so an offline-but-expected camera shows red
    # from its last segment to now). For decommissioned cameras (not in the
    # current config), stop at latest.
    camera_is_live = (
        server._engine is not None
        and camera in getattr(server._engine, "_workers", {})
    )
    live_end = time.time() if camera_is_live else latest
    gap_start = max(from_epoch, earliest)
    gap_end = min(to_epoch, max(latest, live_end))
    gaps: list[dict] = []
    cursor = gap_start
    for ms, me in merged:
        if me <= gap_start or ms >= gap_end:
            continue
        ms_c = max(ms, gap_start)
        me_c = min(me, gap_end)
        if ms_c > cursor:
            gaps.append({"start": cursor, "end": ms_c})
        cursor = max(cursor, me_c)
    if cursor < gap_end:
        # Healthy cameras always have a small trailing gap: the in-progress
        # segment isn't indexed until ffmpeg finalises it, so `latest` lags
        # wall-clock by up to one segment_duration. Suppress that window for
        # live cameras to avoid a phantom red strip glued to the right edge.
        trailing_width = gap_end - cursor
        if not camera_is_live or trailing_width > server._segment_duration:
            gaps.append({"start": cursor, "end": gap_end})

    return {
        "camera": camera,
        "from": from_,
        "to": to,
        "earliest": earliest,
        "latest": latest,
        "segment_count": len(segs),
        "gaps": gaps,
    }


def _merge_segments(segs: list, from_epoch: float, to_epoch: float,
                    min_gap_seconds: float) -> list[list[float]]:
    """Merge segments closer than min_gap_seconds, clipped to the window.

    Returns [[start, end], ...] covered intervals in ascending order.
    Shared by /coverage (gap rendering) and /report/uptime (up/down report)
    so both agree on what counts as a gap.
    """
    merged: list[list[float]] = []
    for s in segs:
        s_start = max(s.start_epoch, from_epoch)
        s_end = min(s.end_epoch, to_epoch)
        if s_end <= s_start:
            continue
        if merged and s_start - merged[-1][1] <= min_gap_seconds:
            merged[-1][1] = max(merged[-1][1], s_end)
        else:
            merged.append([s_start, s_end])
    return merged


def _fmt_local(epoch: float) -> str:
    """Epoch → 'YYYY-MM-DD HH:MM:SS' in the server's local timezone."""
    return datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M:%S")


def _fmt_duration(seconds: float) -> str:
    """Seconds → 'HH:MM:SS' (hours not wrapped, e.g. '26:03:12')."""
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def _camera_up_down_events(camera: str, from_epoch: float,
                           win_end: float, min_gap_seconds: float) -> dict:
    """Compute UP/DOWN intervals for one camera within [from_epoch, win_end].

    UP = interval covered by recorded segments (recording running), DOWN =
    everything else in the window. A live camera's in-progress segment isn't
    indexed until ffmpeg finalises it, so for live cameras a trailing hole of
    up to one segment_duration before `win_end` is counted as UP — same
    reasoning as /coverage's phantom-gap suppression.
    """
    segs = server._index.find_segments(camera, from_epoch, win_end)
    merged = _merge_segments(segs, from_epoch, win_end, min_gap_seconds)

    camera_is_live = (
        server._engine is not None
        and camera in getattr(server._engine, "_workers", {})
    )
    if camera_is_live:
        # Bridge the not-yet-indexed in-progress segment to "now".
        last_end = merged[-1][1] if merged else None
        if last_end is None:
            rec_range = server._index.get_recording_range(camera)
            last_end = rec_range[1] if rec_range else None
        if (last_end is not None
                and 0 < win_end - last_end <= server._segment_duration + min_gap_seconds
                and last_end >= from_epoch - (server._segment_duration + min_gap_seconds)):
            if merged and merged[-1][1] >= from_epoch:
                merged[-1][1] = win_end
            else:
                merged.append([max(from_epoch, last_end), win_end])

    # Walk the window, alternating DOWN (uncovered) / UP (covered).
    events: list[dict] = []
    cursor = from_epoch
    for m_start, m_end in merged:
        if m_start > cursor:
            events.append({"state": "DOWN", "start": cursor, "end": m_start})
        events.append({"state": "UP", "start": max(cursor, m_start), "end": m_end})
        cursor = m_end
    if cursor < win_end:
        events.append({"state": "DOWN", "start": cursor, "end": win_end})

    up_seconds = sum(e["end"] - e["start"] for e in events if e["state"] == "UP")
    window_seconds = win_end - from_epoch
    down_seconds = window_seconds - up_seconds
    return {
        "camera": camera,
        "events": events,
        "up_seconds": up_seconds,
        "down_seconds": down_seconds,
        "uptime_pct": (100.0 * up_seconds / window_seconds) if window_seconds > 0 else 0.0,
        "outages": sum(1 for e in events if e["state"] == "DOWN"),
    }


async def uptime_report(
    from_: str = Query(..., alias="from", description="ISO 8601 window start"),
    to: str = Query(..., description="ISO 8601 window end (clamped to now)"),
    cameras: str | None = Query(
        None, description="Comma-separated camera names; omit for all cameras"),
    # json_schema_extra, not a bare enum= keyword: see get_clip in server.py.
    format: str = Query("xlsx", json_schema_extra={"enum": ["xlsx", "json"]},
                        description="xlsx download or json"),
    min_gap_seconds: float = Query(2.0, ge=0.0, le=60.0),
):
    """Per-camera up/down (recording/not-recording) report for a time window.

    "Up" means segments exist on disk for that interval — i.e. the camera was
    reachable and the recorder was writing. Returns an Excel workbook with a
    Summary sheet (per-camera totals) and an Events sheet (every UP/DOWN
    interval with start, end, duration), or the same data as JSON.
    """
    try:
        from_epoch = datetime.fromisoformat(from_.replace("Z", "+00:00")).timestamp()
        to_epoch = datetime.fromisoformat(to.replace("Z", "+00:00")).timestamp()
    except ValueError:
        raise HTTPException(400, "Invalid timestamp format. Use ISO 8601.")

    win_end = min(to_epoch, time.time())   # can't report the future
    if win_end <= from_epoch:
        raise HTTPException(400, "'to' must be later than 'from' (and not entirely in the future)")

    # Known cameras = anything indexed + anything currently configured, so a
    # configured-but-never-recorded camera reports as 100% down (that IS the
    # information the user wants) instead of 404ing.
    known = set(server._index.get_cameras()) | set(getattr(server._engine, "_workers", {}) or {})
    if cameras:
        requested = [c.strip() for c in cameras.split(",") if c.strip()]
        unknown = [c for c in requested if c not in known]
        if unknown:
            raise HTTPException(404, {
                "error": f"Unknown camera(s): {', '.join(unknown)}",
                "available_cameras": sorted(known),
            })
    else:
        requested = sorted(known)
    if not requested:
        raise HTTPException(404, {"error": "No cameras configured or recorded"})

    reports = [
        _camera_up_down_events(cam, from_epoch, win_end, min_gap_seconds)
        for cam in requested
    ]

    if format == "json":
        return {
            "from": from_, "to": to,
            "window_end_used": datetime.fromtimestamp(
                win_end, tz=timezone.utc).isoformat(),
            "cameras": [
                {**r, "events": [
                    {**e, "duration_seconds": round(e["end"] - e["start"], 1)}
                    for e in r["events"]
                ]} for r in reports
            ],
        }

    # ── xlsx ──
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError:
        raise HTTPException(500, {
            "error": "openpyxl is not installed on the server",
            "detail": "pip install openpyxl (or rebuild the Docker image).",
        })
    import io

    wb = Workbook()
    bold = Font(bold=True)
    fill_down = PatternFill("solid", start_color="FFC7CE")   # light red
    fill_up   = PatternFill("solid", start_color="C6EFCE")   # light green

    # Sheet 1: Summary
    ws = wb.active
    ws.title = "Summary"
    ws.append(["Camera", "Window Start", "Window End", "Up Time", "Down Time",
               "Uptime %", "Outages", "Up Seconds", "Down Seconds"])
    for c in ws[1]:
        c.font = bold
    for r in reports:
        ws.append([
            r["camera"], _fmt_local(from_epoch), _fmt_local(win_end),
            _fmt_duration(r["up_seconds"]), _fmt_duration(r["down_seconds"]),
            round(r["uptime_pct"], 2), r["outages"],
            round(r["up_seconds"], 1), round(r["down_seconds"], 1),
        ])

    # Sheet 2: Events (chronological per camera)
    ws2 = wb.create_sheet("Events")
    ws2.append(["Camera", "State", "Start", "End", "Duration", "Duration (s)"])
    for c in ws2[1]:
        c.font = bold
    for r in reports:
        for e in r["events"]:
            ws2.append([
                r["camera"], e["state"],
                _fmt_local(e["start"]), _fmt_local(e["end"]),
                _fmt_duration(e["end"] - e["start"]),
                round(e["end"] - e["start"], 1),
            ])
            state_cell = ws2.cell(row=ws2.max_row, column=2)
            state_cell.fill = fill_down if e["state"] == "DOWN" else fill_up

    for sheet in (ws, ws2):
        for col_idx in range(1, sheet.max_column + 1):
            width = max(
                (len(str(c.value)) for c in sheet[get_column_letter(col_idx)]
                 if c.value is not None), default=8)
            sheet.column_dimensions[get_column_letter(col_idx)].width = min(width + 2, 40)

    buf = io.BytesIO()
    wb.save(buf)
    stamp_from = datetime.fromtimestamp(from_epoch).strftime("%Y%m%d_%H%M%S")
    stamp_to = datetime.fromtimestamp(win_end).strftime("%Y%m%d_%H%M%S")
    filename = f"uptime_{stamp_from}_to_{stamp_to}.xlsx"
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
