"""GET /cameras/{id}/uptime: one camera's uptime report, as JSON or XLSX.

Split out of routers/cameras.py, whose helpers it shares; mounted beside it
in main.py under the same prefix and authentication.
"""
from __future__ import annotations

import io
import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..models import Camera, CameraUptimeResponse, HealthStatus, UptimeInterval
from .cameras import _DOWN_STATUSES, _UP_STATUSES, _get_camera_or_404
from ..services import uptime_store

router = APIRouter(prefix="/cameras", tags=["cameras"])


def _status_bucket(status: str) -> str:
    """Collapse the five HealthStatus values into the report's three states:
    Up (connected), Down (disconnected + error — both are observed failures),
    No data (unknown + disabled — time we weren't monitoring)."""
    if status in _UP_STATUSES:
        return "Up"
    if status in _DOWN_STATUSES:
        return "Down"
    return "No data"


def _fmt_local_dt(dt: datetime) -> str:
    """Server-local wall-clock time (respects TZ env) — what the report reader expects."""
    return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _fmt_dur(seconds: float) -> str:
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}h {m}m {sec}s"
    if m:
        return f"{m}m {sec}s"
    return f"{sec}s"


def _uptime_xlsx(camera: Camera, rpt: CameraUptimeResponse) -> Response:
    """Excel workbook for one camera's uptime window: Summary + Intervals sheets.

    Same shape as the NVR's /report/uptime export so the two reports read
    alike, but sourced from relay-connectivity events rather than segments on
    disk. Deliberately simpler than the on-screen timeline: intervals are
    collapsed to Up / Down / No data (consecutive same-state spans merged) —
    the audience is facilities/vendors, not operators debugging the relay.
    """
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError:
        raise HTTPException(500, detail="openpyxl is not installed on the server")

    bold = Font(bold=True)
    fills = {
        "Up": PatternFill("solid", start_color="C6EFCE"),       # light green
        "Down": PatternFill("solid", start_color="FFC7CE"),     # light red
        "No data": PatternFill("solid", start_color="E7E6E6"),  # gray
    }

    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws.append(["Camera", "Slug", "Window Start", "Window End", "Uptime %",
               "Outages", "Up Time", "Down Time", "No Data",
               "Up Seconds", "Down Seconds"])
    for c in ws[1]:
        c.font = bold
    ws.append([
        camera.name or "", camera.slug or "",
        _fmt_local_dt(rpt.from_), _fmt_local_dt(rpt.to),
        rpt.uptime_pct if rpt.uptime_pct is not None else "—",
        rpt.outages,
        _fmt_dur(rpt.up_seconds), _fmt_dur(rpt.down_seconds),
        _fmt_dur(rpt.unknown_seconds),
        rpt.up_seconds, rpt.down_seconds,
    ])

    # Merge consecutive intervals that land in the same bucket (a
    # disconnected→error flap is ONE Down row in the report). Intervals are
    # contiguous by construction, so bucket equality is the only test needed.
    merged: list[list] = []  # [bucket, start, end]
    for iv in rpt.intervals:
        bucket = _status_bucket(iv.status)
        if merged and merged[-1][0] == bucket:
            merged[-1][2] = iv.end
        else:
            merged.append([bucket, iv.start, iv.end])

    ws2 = wb.create_sheet("Intervals")
    ws2.append(["Status", "Start", "End", "Duration", "Duration (s)"])
    for c in ws2[1]:
        c.font = bold
    for bucket, start, end in merged:
        dur = (end - start).total_seconds()
        ws2.append([
            bucket,
            _fmt_local_dt(start), _fmt_local_dt(end),
            _fmt_dur(dur), round(dur, 1),
        ])
        ws2.cell(row=ws2.max_row, column=1).fill = fills[bucket]

    for sheet in (ws, ws2):
        for col_idx in range(1, sheet.max_column + 1):
            width = max(
                (len(str(c.value)) for c in sheet[get_column_letter(col_idx)]
                 if c.value is not None), default=8)
            sheet.column_dimensions[get_column_letter(col_idx)].width = min(width + 2, 40)

    buf = io.BytesIO()
    wb.save(buf)
    name = camera.slug or str(camera.id)[:8]
    stamp_from = rpt.from_.astimezone().strftime("%Y%m%d_%H%M%S")
    stamp_to = rpt.to.astimezone().strftime("%Y%m%d_%H%M%S")
    filename = f"uptime_{name}_{stamp_from}_to_{stamp_to}.xlsx"
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/{camera_id}/uptime", response_model=CameraUptimeResponse)
async def camera_uptime(
    camera_id: uuid.UUID,
    hours: int = Query(default=24, ge=1, le=2208, description="Window length (≤ 92 days)"),
    to: Optional[datetime] = Query(default=None, description="Window end; default now (UTC)"),
    from_: Optional[datetime] = Query(
        default=None, alias="from",
        description="Explicit window start; overrides hours (max 92-day window)",
    ),
    format: Literal["json", "xlsx"] = Query(default="json", description="json response or xlsx download"),
    db: AsyncSession = Depends(get_db),
    request: Request = None,
):
    """Status timeline reconstructed from camera_status_events.

    The window is 'from'→'to' when 'from' is given (custom export ranges),
    otherwise the trailing 'hours' before 'to'. It is seeded with the last
    transition at/before its start (or 'unknown' when history doesn't reach
    back that far), then each event in range opens a new interval. Uptime %
    counts monitored time only — unknown/disabled spans are excluded from the
    denominator.

    format=xlsx returns the same data as an Excel download (Summary +
    Intervals), simplified to three states: Up / Down / No data.
    """
    camera = await _get_camera_or_404(camera_id, db)

    to_dt = to or datetime.now(tz=timezone.utc)
    if to_dt.tzinfo is None:
        to_dt = to_dt.replace(tzinfo=timezone.utc)
    if from_ is not None:
        from_dt = from_ if from_.tzinfo else from_.replace(tzinfo=timezone.utc)
        if from_dt >= to_dt:
            raise HTTPException(status_code=400, detail="'from' must be earlier than 'to'")
        if to_dt - from_dt > timedelta(days=92):
            raise HTTPException(status_code=400, detail="Window cannot exceed 92 days")
    else:
        from_dt = to_dt - timedelta(hours=hours)

    seed = await uptime_store.camera_seed(db, camera.id, from_dt)
    events = await uptime_store.camera_events(db, camera.id, from_dt, to_dt)

    intervals: list[UptimeInterval] = []
    cur_status = seed or HealthStatus.UNKNOWN.value
    cur_start = from_dt
    for status, changed_at in events:
        if status == cur_status:
            continue
        intervals.append(UptimeInterval(status=cur_status, start=cur_start, end=changed_at))
        cur_status, cur_start = status, changed_at
    intervals.append(UptimeInterval(status=cur_status, start=cur_start, end=to_dt))

    up = down = unknown = 0.0
    outages = 0
    in_outage = False
    for iv in intervals:
        dur = (iv.end - iv.start).total_seconds()
        if iv.status in _UP_STATUSES:
            up += dur
            in_outage = False
        elif iv.status in _DOWN_STATUSES:
            down += dur
            if not in_outage:
                outages += 1
            in_outage = True
        else:
            unknown += dur
            in_outage = False

    monitored = up + down
    rpt = CameraUptimeResponse(
        camera_id=camera.id,
        slug=camera.slug,
        from_=from_dt,
        to=to_dt,
        uptime_pct=round(up / monitored * 100, 2) if monitored > 0 else None,
        outages=outages,
        up_seconds=round(up, 1),
        down_seconds=round(down, 1),
        unknown_seconds=round(unknown, 1),
        intervals=intervals,
    )
    if format == "xlsx":
        # Excel export is policy-gated (Roles & permissions → report export);
        # the JSON timeline stays open to any authenticated principal.
        if request is not None:
            from ..security import get_principal
            from ..services import policy as policy_svc
            await policy_svc.require(await get_principal(request), "export_reports")
        return _uptime_xlsx(camera, rpt)
    return rpt
