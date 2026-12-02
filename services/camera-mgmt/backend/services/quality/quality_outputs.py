"""quality_outputs.py — what a Quality review decision sends, and how it went.

docs/features/qa-event-review-decision-outputs.md. Administration → Quality
review → "When a reviewer decides" lists:

  * Approved: Kafka or webhook destinations (the Event integrations records,
    D1), each with a message format (D3) and the kinds of item it takes (P2);
  * Rejected: one Label Studio destination, which receives the item as a
    false-positive sample, in the project mapped to its label (D2, P1).

THE DECISION WRITES THE MESSAGE, THE SENDER SENDS IT. `on_decision` runs inside
`quality_review.decide`'s transaction, after its conditional UPDATE won, and
inserts ONE `event_outbox` row naming every destination as a route. Delivery,
retries, leases and receipts are the Event integrations router and sender,
unchanged. A slow broker never slows a decision, and a decision that lost the
race wrote nothing, so a race produces one set of messages.

ONE MESSAGE PER DECISION (P3). The outbox `message_id` is
uuid5(type, review id) and the insert does nothing on a duplicate. A review is
decided once (pending → approved/rejected, never back), so nothing — a reload,
a restart, a retried request — can queue a second copy. The webhook adapter
already sends `message_id` as `Idempotency-Key`, so a receiver can drop a
retry it already has.

THE FRAME IS THE ITEM'S OWN (criterion 8). It is read when the message is
sent, not copied into the outbox: an AI event's kept recorded frame
(`quality_review.evidence`, which never takes a live frame) or the still a
label was drawn on. With no frame the message still goes, saying
`frame: {"state": "unavailable", "reason": …}`. Reading it at send time also
means an erasure that removed the frame is honoured by a later retry.

WHAT THE ITEM SHOWS. `status_for` reads the outbox row and its deliveries per
destination: queued, sent, failed with the receiver's reason. A route with no
delivery after routing means the destination was off or removed when the
router reached it, and is shown as not sent, never dropped silently.
"""
from __future__ import annotations

import base64
import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional, Sequence

import structlog
from sqlalchemy import DateTime, cast, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from backend.config import settings
from backend.models import AnalyticsEvent, Annotation, Camera, EventDelivery, EventDestination, EventIntegrationSettings, EventOutbox, QualityReview
from backend.services.event_delivery.envelope import build, CameraRef, iso, playback_link, public_base_url
from backend.services.event_delivery.outbox import destination_snapshot
from backend.services.event_delivery.routing import max_age

log = structlog.get_logger(__name__)

APPROVED, REJECTED = "quality.approved", "quality.rejected"
TYPES = (APPROVED, REJECTED)
APPROVE_KINDS = ("webhook", "kafka")
REJECT_KIND = "labelstudio"
FORMATS = ("vms", "qa_event_updated")
ALL_KINDS = ["annotation", "ai_event"]

NO_PROJECT = "No Label Studio project for this label"
#: Kafka's default message limit is 1 MB and base64 adds a third.
_KAFKA_FRAME_MAX = 700_000


# ── Settings ────────────────────────────────────────────────────────────────


def approve_out(value: Any) -> list[dict]:
    out = []
    for o in value or []:
        if isinstance(o, Mapping) and o.get("destination_id"):
            out.append({"destination_id": str(o["destination_id"]),
                        "format": o.get("format") if o.get("format") in FORMATS else "vms",
                        "kinds": [k for k in (o.get("kinds") or ALL_KINDS) if k in ALL_KINDS] or ALL_KINDS})
    return out


def reject_out(value: Any) -> dict:
    v = value if isinstance(value, Mapping) else {}
    return {"enabled": bool(v.get("enabled")),
            "destination_id": str(v["destination_id"]) if v.get("destination_id") else None,
            "kinds": [k for k in (v.get("kinds") or ALL_KINDS) if k in ALL_KINDS] or ALL_KINDS}


async def validate(db, on_approve: Optional[list], on_reject: Optional[dict]) -> None:
    """Refuse a setting that names a destination that does not exist or is the
    wrong kind. Raises ValueError with an operator-facing sentence."""
    ids = [o["destination_id"] for o in (on_approve or [])]
    if on_reject and on_reject.get("destination_id"):
        ids.append(on_reject["destination_id"])
    if not ids:
        if on_reject and on_reject.get("enabled"):
            raise ValueError("Choose a Label Studio destination for rejections")
        return
    kinds = dict((await db.execute(
        select(EventDestination.id, EventDestination.kind)
        .where(EventDestination.id.in_([uuid.UUID(str(i)) for i in ids])))).all())
    for o in on_approve or []:
        kind = kinds.get(uuid.UUID(str(o["destination_id"])))
        if kind is None:
            raise ValueError("An approval destination no longer exists. Reload and choose again.")
        if kind not in APPROVE_KINDS:
            raise ValueError("Approvals can be sent to Kafka or webhook destinations only")
    if on_reject and on_reject.get("enabled"):
        if not on_reject.get("destination_id"):
            raise ValueError("Choose a Label Studio destination for rejections")
        kind = kinds.get(uuid.UUID(str(on_reject["destination_id"])))
        if kind is None:
            raise ValueError("The Label Studio destination no longer exists. Reload and choose again.")
        if kind != REJECT_KIND:
            raise ValueError("Rejections can be sent to a Label Studio destination only")


def project_for(config: Mapping[str, Any], label: str) -> Optional[int]:
    """The Label Studio project for this label: its own, else the default."""
    projects = config.get("projects") or {}
    return projects.get(label) or config.get("default_project") or None


# ── Writing the message (inside the decision's transaction) ─────────────────


def _percent(box: Optional[Mapping[str, float]]) -> Optional[list[float]]:
    if not box:
        return None
    return [round(box[k] * 100.0, 4) for k in ("x", "y", "width", "height")]


async def _item(db, review, annotation) -> dict:
    """What was decided on: the label or AI event, without its picture."""
    from backend.services.quality import quality_review as qr
    item: dict[str, Any] = {"kind": review.kind, "label": review.label,
                            "occurred_at": iso(review.occurred_at)}
    if annotation is not None:
        box = qr.annotation_box(annotation)
        item.update(annotation_id=annotation.id.hex, box=box, box_percent=_percent(box),
                    frame_size={"width": annotation.frame_width, "height": annotation.frame_height}
                    if annotation.frame_width and annotation.frame_height else None,
                    drawn_by=annotation.created_by, source="operator")
    elif review.event_id is not None:
        c = AnalyticsEvent.__table__.c
        ev = (await db.execute(select(c.attributes, c.zone, c.confidence, c.object_class)
                               .where(c.id == review.event_id))).mappings().first() or {}
        box = qr.event_box(ev.get("attributes"))
        item.update(event_id=str(review.event_id), box=box, box_percent=_percent(box),
                    frame_size=None, zone=ev.get("zone"), confidence=ev.get("confidence"),
                    object_class=ev.get("object_class"), source="detector")
    return item


def _hold_still(annotation: Optional[Annotation], routes: Sequence[dict], now: datetime) -> None:
    """Keep a label's still until its messages can no longer be sent.

    The still is read when a message is SENT, not when it is queued. Rejecting
    puts a label back on the ordinary clock measured from capture, so a label
    rejected more than `annotation_ttl_minutes` after it was drawn is already
    past its expiry: the hourly retention sweep deleted it — and, by cascade,
    its review — before a retry to a Label Studio that was down, which then
    failed for good with "no kept frame". The router gives each delivery a
    deadline of the message's time plus the destination's max age, so the
    still lives at least that long. Only ever later: a deliberate keep
    (expires_at NULL) or a longer clock is left alone.
    """
    if annotation is None or annotation.expires_at is None or not routes:
        return
    hold = now + timedelta(seconds=max(max_age(r["destination"]) for r in routes))
    if annotation.expires_at < hold:
        annotation.expires_at = hold


async def on_decision(db, review: QualityReview, *, state: str, annotation: Optional[Annotation],
                      actor: str, reason: Optional[str], now: datetime) -> int:
    """Queue what this decision sends, in the CALLER'S transaction. Returns how
    many destinations it was queued for (0 when the settings send nothing).

    Sets `review.output_note` when the settings say to send and this item
    cannot be (no Label Studio project for its label). Never raises for a
    destination problem: the decision stands whatever happens to its message.
    """
    from backend.services.quality import quality_review as qr
    config = await qr.get_config(db)
    routes, note = [], None
    if state == "approved":
        wanted = [o for o in approve_out(config.on_approve) if review.kind in o["kinds"]]
    else:
        rej = reject_out(config.on_reject)
        wanted = ([{"destination_id": rej["destination_id"], "format": "labelstudio"}]
                  if rej["enabled"] and rej["destination_id"] and review.kind in rej["kinds"] else [])
    if not wanted:
        return 0
    dests = {str(d.id): d for d in (await db.execute(select(EventDestination).where(
        EventDestination.id.in_([uuid.UUID(o["destination_id"]) for o in wanted])))).scalars().all()}
    for o in wanted:
        dest = dests.get(o["destination_id"])
        if dest is None:
            note = "A destination in the settings no longer exists"
            continue
        snap = destination_snapshot(dest)
        snap["quality_format"] = o["format"]
        if dest.kind == REJECT_KIND:
            project = project_for(dest.config or {}, review.label)
            if not project:
                note = NO_PROJECT
                continue
            snap["project"] = int(project)
        routes.append({"destination": snap, "subscriptions": []})
    if note:
        await db.execute(update(QualityReview).where(QualityReview.id == review.id)
                         .values(output_note=note))
    if not routes:
        return 0
    cam = (await db.execute(select(Camera).where(Camera.slug == review.camera_slug))).scalar_one_or_none()
    if cam is None:
        await db.execute(update(QualityReview).where(QualityReview.id == review.id)
                         .values(output_note="The camera no longer exists, so nothing was sent"))
        return 0
    _hold_still(annotation, routes, now)
    item = await _item(db, review, annotation)
    base = public_base_url(await db.get(EventIntegrationSettings, 1))
    env = build(APPROVED if state == "approved" else REJECTED, str(review.id), "quality_review",
                CameraRef(cam.id, cam.slug, cam.name or cam.slug), now, now,
                {"review_id": str(review.id), "decision": state, "decided_by": actor,
                 "decided_at": iso(now), "reason": (reason or "").strip() or None, "item": item,
                 "sensor_id": str(cam.sensor_id) if getattr(cam, "sensor_id", None) else cam.slug})
    # The link opens the incident, not the moment of the decision.
    env["links"] = {"playback": playback_link(base, cam.slug, review.occurred_at)}
    await db.execute(pg_insert(EventOutbox).values(
        message_id=uuid.UUID(env["message_id"]), type=env["type"], subject_id=str(review.id),
        camera_id=cam.id, envelope=env, routes=routes, created_at=func.clock_timestamp(),
        occurred_at=now).on_conflict_do_nothing(index_elements=["message_id"]))
    return len(routes)


# ── Sending (called by the event sender, outside any transaction) ───────────


def jpeg_size(blob: bytes) -> Optional[tuple[int, int]]:
    """(width, height) from a JPEG's frame header, or None."""
    i = 2
    try:
        while i < len(blob) - 9:
            if blob[i] != 0xFF:
                return None
            marker = blob[i + 1]
            length = int.from_bytes(blob[i + 2:i + 4], "big")
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h = int.from_bytes(blob[i + 5:i + 7], "big")
                w = int.from_bytes(blob[i + 7:i + 9], "big")
                return (w, h) if w and h else None
            i += 2 + length
    except (IndexError, ValueError):
        return None
    return None


async def load_frame(env: Mapping[str, Any]) -> tuple[Optional[bytes], str]:
    """The item's kept frame, read now: (bytes, 'attached') or (None, reason)."""
    from backend.db import AsyncSessionLocal
    from backend.services.quality import quality_review as qr
    review_id = env["data"]["review_id"]
    try:
        async with AsyncSessionLocal() as db:
            blob, reason = await qr.evidence(db, uuid.UUID(review_id))
    except Exception as exc:                                    # noqa: BLE001 — sent without a frame
        log.warning("quality_outputs.frame_failed", review_id=review_id, error=type(exc).__name__)
        return None, "unreachable"
    if blob:
        return blob, "attached"
    return None, {"not_found": "item_deleted"}.get(reason, reason or "unavailable")


def frame_field(frame: Optional[bytes], reason: str, *, limit: int) -> dict:
    if frame and len(frame) > limit:
        frame, reason = None, "too_large"
    if not frame:
        return {"state": "unavailable", "reason": reason}
    return {"state": "attached", "content_type": "image/jpeg", "size": len(frame),
            "sha256": hashlib.sha256(frame).hexdigest(),
            "base64": base64.b64encode(frame).decode()}


def vms_body(env: Mapping[str, Any], frame: Optional[bytes], reason: str, *, limit: int) -> dict:
    """The Event integrations envelope with the item's frame (D3 "VMS")."""
    body = {k: v for k, v in env.items() if not k.startswith("_")}
    body["data"] = {**env["data"], "frame": frame_field(frame, reason, limit=limit)}
    return body


def qa_event_updated(env: Mapping[str, Any], frame: Optional[bytes]) -> dict:
    """The QA app's `EventUpdated`, for consumers that already read it (D3).

    Built on the record shape the QA sink sends that app (qa_sink.build_payload:
    percent boxes, a colon in `imgsz`), with `type: EventUpdated` and
    `status: APPROVED`. A field VMS cannot fill is left out, never invented:
    no image URL (VMS does not publish frames to a bucket here), no `imgsz`
    when the frame's size is unknown, and `confidence` 1.0 only for a box a
    person drew.
    """
    d, item = env["data"], env["data"]["item"]
    size = item.get("frame_size")
    if not size and frame:
        wh = jpeg_size(frame)
        size = {"width": wh[0], "height": wh[1]} if wh else None
    out: dict[str, Any] = {
        "type": "EventUpdated",
        # The legacy QA feed (qa_sink.py) sends a label's id as str(uuid), and
        # it is the QA app's primary key: the same box sent both ways must hit
        # the same row there. The VMS format uses the API's 32-hex form.
        "id": (str(uuid.UUID(item["annotation_id"])) if item.get("annotation_id")
               else item.get("event_id")),
        "sensor_id": d.get("sensor_id") or env["camera"]["slug"],
        "status": "APPROVED",
        "created_at": item["occurred_at"],
        "updated_at": d["decided_at"],
        "approved_by": d["decided_by"],
        "count": 1,
    }
    if size:
        out["imgsz"] = f"{size['width']}:{size['height']}"
    if item.get("box_percent"):
        box = {"xywh": item["box_percent"], "class_name": item["label"], "subcategory": item["label"]}
        if item["kind"] == "annotation":
            box["confidence"] = 1.0
        elif item.get("confidence") is not None:
            box["confidence"] = item["confidence"]
        out["absolute_bbox"] = [box]
    else:
        out["absolute_bbox"] = []
    return out


async def prepare(env: dict, target: Any) -> tuple[Optional[bytes], str]:
    """Render a decision message for one destination, in place.

    Kafka and webhook get `_body` (body_bytes sends it); Label Studio gets the
    frame bytes. Returns (frame for the adapter, label for the receipt).
    """
    frame, label = await load_frame(env)
    if target.kind == REJECT_KIND:
        env["_frame_reason"] = label
        return frame, label[:16]
    if getattr(target, "quality_format", "vms") == "qa_event_updated":
        env["_body"] = qa_event_updated(env, frame)
        return None, "not_carried"
    limit = settings.events_media_max_bytes
    if target.kind == "kafka":
        limit = min(limit, _KAFKA_FRAME_MAX)
    env["_body"] = vms_body(env, frame, label, limit=limit)
    sent = env["_body"]["data"]["frame"]
    return None, (sent["state"] if sent["state"] == "attached" else sent["reason"])[:16]


# ── What the item shows ─────────────────────────────────────────────────────

_WORDS = {"pending": "Queued", "sending": "Sending", "retrying": "Retrying", "sent": "Sent",
          "failed": "Failed", "expired": "Expired", "suppressed": "Cancelled"}


async def status_for(db, review_ids: Sequence[uuid.UUID]) -> dict[str, list[dict]]:
    """Per review, one line per destination its decision was queued for."""
    if not review_ids:
        return {}
    rows = (await db.execute(
        select(EventOutbox).where(EventOutbox.type.in_(TYPES),
                                  EventOutbox.subject_id.in_([str(i) for i in review_ids])))).scalars().all()
    if not rows:
        return {}
    deliveries = {}
    for d in (await db.execute(select(EventDelivery).where(
            EventDelivery.outbox_seq.in_([r.seq for r in rows])))).scalars().all():
        deliveries[(d.outbox_seq, str(d.destination_id))] = d
    out: dict[str, list[dict]] = {}
    for row in rows:
        lines = out.setdefault(row.subject_id, [])
        cancelled = (row.envelope or {}).get("_cancelled")
        for route in row.routes or []:
            dest = route["destination"]
            d = deliveries.get((row.seq, dest["id"]))
            line = {"destination_id": dest["id"], "destination": dest["name"], "kind": dest["kind"],
                    "format": dest.get("quality_format"), "project": dest.get("project")}
            if d is not None:
                line.update(state=d.state, attempts=d.attempts, last_error=d.last_error,
                            sent_at=iso(d.sent_at), provider_ref=d.provider_ref)
            elif cancelled:
                line.update(state="suppressed", attempts=0, last_error="Cancelled: erased by a data-subject request")
            elif row.routed_at is None:
                line.update(state="pending", attempts=0, last_error=None)
            else:
                line.update(state="failed", attempts=0,
                            last_error="Not sent: the destination was off or removed")
            line["text"] = _WORDS.get(line["state"], line["state"])
            lines.append(line)
    return out


# ── Erasure ─────────────────────────────────────────────────────────────────


async def cancel_range(db, camera_id: Any, from_dt: datetime, to_dt: datetime) -> Optional[int]:
    """Data-subject erasure: cancel every decision message about an item of this
    camera inside the window that has not gone yet. Returns how many, or None
    on failure so the erasure record says "could not", not "nothing".

    Messages hold no picture (the frame is read at send time, and erasure has
    already removed it), but they do hold the box, the time and the reviewer's
    words about a person in that window, so they must not leave afterwards.
    Taken under the router's lock, so a row cannot be routed halfway through.
    """
    try:
        try:
            cam_id = uuid.UUID(str(camera_id))
        except ValueError:                      # a slug, as quality_review.erase_range allows
            cam_id = (await db.execute(select(Camera.id).where(Camera.slug == str(camera_id)))).scalar()
            if cam_id is None:
                return 0
        await db.execute(text("SELECT pg_advisory_xact_lock(6531002)"))
        item_at = cast(EventOutbox.envelope["data"]["item"]["occurred_at"].astext,
                       DateTime(timezone=True))
        rows = (await db.execute(select(EventOutbox.seq, EventOutbox.routed_at).where(
            EventOutbox.type.in_(TYPES), EventOutbox.camera_id == cam_id,
            item_at >= from_dt, item_at <= to_dt))).all()
        if not rows:
            await db.commit()
            return 0
        unrouted = [s for s, routed in rows if routed is None]
        cancelled = 0
        if unrouted:
            result = await db.execute(
                # Marked routed so the router never fans it out; the routes stay
                # so the item still names each destination, as cancelled.
                update(EventOutbox).where(EventOutbox.seq.in_(unrouted))
                .values(routed_at=func.now(), envelope=EventOutbox.envelope.op("||")(
                    func.jsonb_build_object("_cancelled", "erased")))
                .returning(EventOutbox.seq))
            cancelled += len(result.all())
        result = await db.execute(
            update(EventDelivery).where(
                EventDelivery.outbox_seq.in_([s for s, _ in rows]),
                EventDelivery.state.in_(("pending", "retrying")))
            .values(state="suppressed", last_error="Cancelled: erased by a data-subject request",
                    lease_owner=None, lease_until=None)
            .returning(EventDelivery.id))
        cancelled += len(result.all())
        await db.commit()
        return cancelled
    except Exception as exc:                                    # noqa: BLE001
        await db.rollback()
        log.warning("quality_outputs.cancel_failed", camera=str(camera_id), error=type(exc).__name__)
        return None
