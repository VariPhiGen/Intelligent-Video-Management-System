"""Full-filter event aggregates, independent of the event log's page cursor.

Only registered cameras and unexpired events, using the same query as the log.
GROUPING SETS computes the histogram and breakdowns together; raw events never
leave PostgreSQL. Counts describe stored events, not unique people/incidents.
"""
import math
from datetime import datetime, timedelta, timezone

from sqlalchemy import BigInteger, func, select, tuple_

from backend.services.events import ai_events

STEPS = (60, 300, 900, 3600, 10800, 21600, 86400, 604800, 2592000, 31536000)
MAX_BUCKETS = 48
# With no `from`, a summary covers the DEFAULT_WINDOW before `to` (or now),
# not every retained event: the page opens on "the last day", and a week of
# retention would otherwise flatten today into one or two bars.
DEFAULT_WINDOW = timedelta(hours=24)


def bucket_seconds(span: float) -> int:
    return next((step for step in STEPS if max(1, span) / step <= MAX_BUCKETS),
                math.ceil(max(1, span) / MAX_BUCKETS / 86400) * 86400)


async def summarize(db, filters: ai_events.EventFilter) -> dict:
    now = datetime.now(timezone.utc)
    # Pagination must never change a summary. Reconstruct only real filters.
    frm = filters.frm if filters.frm is not None else (filters.to or now) - DEFAULT_WINDOW
    filters = ai_events.EventFilter(camera_ids=filters.camera_ids, activity=filters.activity,
                                   frm=frm, to=filters.to)
    base = ai_events.events_query(filters).order_by(None).limit(None).subquery()
    last = (await db.execute(select(func.max(base.c.started_at)))).scalar()
    start = filters.frm
    end = filters.to or max(now, last or now)
    if start > end:
        end = start
    step = bucket_seconds((end - start).total_seconds())
    # Epoch-aligned bins make the graph stable as new events arrive.
    bucket = (func.floor(func.extract("epoch", base.c.started_at) / step) * step).cast(BigInteger)
    rows = (await db.execute(select(
        bucket.label("bucket"), base.c.activity, base.c.camera_slug, base.c.camera_name,
        func.count().label("count"), func.max(base.c.started_at).label("last"),
    ).group_by(func.grouping_sets(tuple_(bucket), tuple_(base.c.activity),
                                 tuple_(base.c.camera_slug, base.c.camera_name))))).mappings().all()
    histogram, activities, cameras = {}, [], []
    catalog = await ai_events.load_catalog(db)
    latest = None
    for row in rows:
        n = int(row["count"])
        if row["bucket"] is not None:
            histogram[int(row["bucket"])] = n
            latest = max(latest or row["last"], row["last"])
        elif row["activity"] is not None:
            key = row["activity"]
            activities.append({**ai_events.activity_meta(key, catalog), "count": n})
        elif row["camera_slug"] is not None:
            cameras.append({"slug": row["camera_slug"], "name": row["camera_name"] or row["camera_slug"], "count": n})
    left = math.floor(start.timestamp() / step) * step
    right = max(left, math.floor(end.timestamp() / step) * step)
    if histogram:
        left, right = min(left, min(histogram)), max(right, max(histogram))
    # A concurrent late arrival may widen the range. Re-bin already aggregated
    # counts rather than returning an unbounded number of empty buckets.
    if (right - left) / step + 1 > MAX_BUCKETS + 1:
        factor = math.ceil(((right - left) / step + 1) / MAX_BUCKETS)
        step *= factor
        merged = {}
        for at, n in histogram.items():
            at = at // step * step
            merged[at] = merged.get(at, 0) + n
        histogram = merged
        left, right = left // step * step, right // step * step
    iso = lambda at: datetime.fromtimestamp(at, timezone.utc).isoformat()
    buckets = [{"start": iso(at), "end": iso(at + step), "count": histogram.get(at, 0)}
               for at in range(left, right + 1, step)]
    activities.sort(key=lambda a: (-a["count"], a["label"], a["key"]))
    cameras.sort(key=lambda c: (-c["count"], c["name"], c["slug"]))
    return {"generated_at": now.isoformat(), "from": start.isoformat(), "to": end.isoformat(),
            "total": sum(histogram.values()), "camera_count": len(cameras), "activity_count": len(activities),
            "latest_at": latest.isoformat() if latest else None, "bucket_seconds": step,
            "buckets": buckets, "activities": activities, "cameras": cameras}
