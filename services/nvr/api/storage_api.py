"""GET /storage and PUT /storage/limit.

State lives in api.server (set by create_app); it is read here as
`server.<name>` at call time so that assignment, and tests that
monkeypatch it, are always seen.
"""

from fastapi import HTTPException, Query
from storage import capacity

from api import server


async def storage_stats():
    """Storage usage statistics."""
    cameras = server._index.get_cameras()
    per_camera = {}
    for cam in cameras:
        size = server._index.total_size(cam)
        normal, cold = server._index.size_split(cam)
        normal_range, cold_range = server._index.range_split(cam)
        per_camera[cam] = {
            "bytes": size,
            "gb": round(size / (1024**3), 2),
            # Full-quality (recent) vs groomed keyframe-only (aged-out) footage.
            "normal_bytes": normal,
            "cold_bytes": cold,
            # [earliest_start, latest_end] epochs per tier, null when empty.
            "normal_range": normal_range,
            "cold_range": cold_range,
        }
    total = server._index.total_size()
    total_normal, total_cold = server._index.size_split()
    total_normal_range, total_cold_range = server._index.range_split()
    limit = server._storage_settings.max_storage_bytes if server._storage_settings else None
    # Free space is measured live, not cached: the operator opens this screen to
    # decide a cap, and a stale headroom figure is exactly the one that lets them
    # set a cap the volume cannot honour.
    head = capacity.probe(server._storage_path, footage_bytes=total)
    result = {
        "total_bytes": total,
        "total_gb": round(total / (1024**3), 2),
        "normal_bytes": total_normal,
        "cold_bytes": total_cold,
        "normal_range": total_normal_range,
        "cold_range": total_cold_range,
        # Appliance groom-after default (days; 0 = grooming disabled).
        "groom_after_days_default": server._groom_default_days,
        "limit_bytes": limit,
        "limit_gb": (round(limit / (1024**3), 2) if limit else None),
        "usage_pct": (round(100 * total / limit, 2) if limit else None),
        # The largest cap this volume can honour, and the disk it was measured
        # on. Both null when the probe failed — the UI then falls back to the
        # absolute bound, matching set_storage_limit's fail-open behaviour.
        "max_limit_bytes": (head.max_cap_bytes if head else None),
        "max_limit_gb": (head.max_cap_gb if head else None),
        "disk": (head.as_dict() if head else None),
        # Storage pressure: one state plus the reasons for it. The disk half was
        # already visible in three places; the CAP half was visible nowhere, and
        # a binding cap silently shortens retention rather than breaking
        # anything. Null when alerting is not wired.
        "pressure": (server._alerter.snapshot() if server._alerter else None),
        "per_camera": per_camera,
    }
    return result


async def set_storage_limit(gb: float | None = Query(None, ge=0, le=1_000_000)):
    """Set the global storage size cap (GB). 0 or omitted = uncapped (age-based
    retention only). Persisted so it survives a restart; takes effect on the
    retention loop's next pass. Lowering it below current usage deletes the
    oldest footage across ALL cameras — the caller is expected to confirm.

    Rejected with 400 when the cap exceeds what the storage volume can honour
    (see storage/capacity.py). A larger cap is not a larger limit: the disk-floor
    evictor reclaims space at DISK_FLOOR_FREE_PCT regardless of the cap, so the
    number would be recorded, displayed, and never enforced. The ceiling counts
    footage already on disk, so it measures the volume rather than this instant's
    leftover free space — but it is not a promise that an existing cap can always
    be re-saved: a volume whose non-footage data has grown into the reserve gets
    a ceiling below its current cap, and must be lowered. That is the intended
    answer, since such a cap is already being overridden by the disk floor.
    """
    if server._storage_settings is None:
        raise HTTPException(500, "Storage settings not available")
    limit_bytes = int(gb * (1024 ** 3)) if gb else None

    if limit_bytes:
        head = capacity.probe(server._storage_path, footage_bytes=server._index.total_size())
        # head is None when the volume could not be measured. Fail open: a stat
        # failure must not be the thing that stops an operator setting a cap.
        if head is not None and limit_bytes > head.max_cap_bytes:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Storage cap of {capacity.humanize(limit_bytes)} is larger than "
                    f"{head.path} can hold. Maximum is {head.max_cap_gb} GB — "
                    f"{capacity.humanize(head.free_bytes)} free plus "
                    f"{capacity.humanize(head.footage_bytes)} already recorded, "
                    f"keeping {capacity.RESERVE_FREE_PCT:g}% of the disk free for "
                    f"clips and the segment index."
                ),
            )

    server._storage_settings.set_max_storage_bytes(limit_bytes)
    return {"status": "ok", "limit_gb": gb or None, "limit_bytes": limit_bytes}
