"""quality_review.py — the Quality page: manual labels and AI events checked in VMS.

Two things can be enrolled, each behind its own switch on the one-row
`quality_review_config` (both off by default):

  * a box an operator drew on playback, which would otherwise be queued for the
    external QA application straight away (`qa_sink`), and
  * a newly inserted AI activity event.

ENROLMENT IS PART OF THE WRITE THAT CREATES THE THING. The annotation route and
`ai_events.record` call in here inside their own transaction, so "this exists"
and "this is waiting for review" commit together or not at all. There is no
backfill and no sweep that enrols after the fact.

APPROVAL IS NOT PUBLICATION. Approving a manual label calls `qa_sink.enqueue`
in the decision's transaction when the sink is publishable (the legacy label
feed); the relay then owns delivery and its own state. When there is no
destination the approval is still recorded, and `publish_state` says "not
published" rather than implying it went somewhere. Separately, any decision
queues what Administration → Quality review → "When a reviewer decides" says
to send (services/quality/quality_outputs.py), in the same transaction, and the item
shows each destination's own state.

ONE DECISION WINS. `decide` is a conditional UPDATE on (state = pending,
revision = what the reviewer saw). Under READ COMMITTED a second writer blocks
on the first, re-checks the WHERE after it commits, and matches nothing, so the
loser gets a conflict instead of overwriting. A relabel bumps the revision for
the same reason: a decision made against the old class is stale.

VOLUME GUARD (migration 085). A busy activity can emit thousands of events an
hour, and a queue nobody can clear is worse than none. Two limits apply at
enrolment, in the same transaction: an event for an object that already has a
review within `ai_dedupe_minutes` is a repeat (same camera, activity and group
key, which is the producer's dedupe key, else its track id), and at most
`ai_hourly_cap` reviews per activity are queued per rolling hour. What either
limit turns away is COUNTED in `quality_review_skips` and shown on the page:
"N more not queued", never a silent drop. Both checks run under a
per-activity advisory lock held to the end of the ingest transaction, so two
batches arriving together cannot both read "99 queued" and both enrol: the
second waits, then sees the first's reviews. Locks are taken in sorted order,
so two batches with the same activities cannot deadlock.

EVIDENCE (migration 085). An AI event's frame used to be pulled from the
recording every time someone opened it, so groomed footage or a recorder that
was down showed "no recording". It is now captured ONCE, by `capture_due`
shortly after enrolment (the recording at the event's start has to exist
first), and kept in the object store (migration 086; the row only when no
object store is configured). Until it is stored, opening the item still asks
the NVR, and a frame got that way is kept too. Kept frames are under a total
size limit (`evidence_max_mb`); see *Storage* below for the limit, deletion
order and erasure.

RETENTION. A pending manual label is kept for the review window, measured from
capture, because the default two-day annotation clock is shorter than a queue
reliably drains. An AI event is NEVER extended: it keeps its camera's retention,
which is also how long its footage exists. Either way the review row is a
CASCADE child, so it disappears with what it reviews; the sweeps log how many
were still pending when that happened.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping, Optional, Sequence

import structlog
from sqlalchemy import and_, func, select, text, true, update

from backend.config import settings
from backend.models import Annotation, AnalyticsEvent, QaPublishOutbox, QualityReview, QualityReviewConfig, QualityReviewEvidence, QualityReviewSkip
from sqlalchemy.dialects.postgresql import insert as pg_insert
from backend.services import nvr_client, object_store
from backend.services.quality import qa_sink, quality_outputs

log = structlog.get_logger(__name__)

#: `kept_reason` while a manual label waits. Reject restores the normal clock
#: only when the reason is still this one, so a deliberate keep is never undone.
AWAITING_REASON = "Awaiting quality review"
#: Approved with no QA destination: still on the review-window clock.
APPROVED_REASON = "Approved in quality review, not published"

_CONFIG_ID = 1


# ── Settings ────────────────────────────────────────────────────────────────


async def get_config(db) -> QualityReviewConfig:
    """The stored row, or an unsaved one carrying every default.

    Reading never inserts: an appliance that has never opened the Quality page
    must behave exactly as it did before this feature existed.
    """
    row = await db.get(QualityReviewConfig, _CONFIG_ID)
    if row is not None:
        return row
    return QualityReviewConfig(id=_CONFIG_ID, review_annotations=False,
                               review_ai_events=False, ai_activities=[],
                               review_window_minutes=10080,
                               ai_dedupe_minutes=10, ai_hourly_cap=100,
                               evidence_max_mb=2048, on_approve=[], on_reject={})


async def save_config(db, values: Mapping[str, Any], *, actor: str) -> QualityReviewConfig:
    row = await db.get(QualityReviewConfig, _CONFIG_ID)
    if row is None:
        row = QualityReviewConfig(id=_CONFIG_ID)
        db.add(row)
    for key, value in values.items():
        if key in ("on_approve", "on_reject") and value is None:
            continue                     # omitted: keep what is saved
        setattr(row, key, value)
    row.updated_by = actor
    row.updated_at = datetime.now(timezone.utc)
    await db.commit()
    return row


def config_out(row: QualityReviewConfig) -> dict:
    return {
        "review_annotations": bool(row.review_annotations),
        "review_ai_events": bool(row.review_ai_events),
        "ai_activities": list(row.ai_activities or []),
        "review_window_minutes": int(row.review_window_minutes or 10080),
        "ai_dedupe_minutes": int(row.ai_dedupe_minutes if row.ai_dedupe_minutes is not None else 10),
        "ai_hourly_cap": int(row.ai_hourly_cap or 100),
        "evidence_max_mb": int(row.evidence_max_mb or 2048),
        "on_approve": quality_outputs.approve_out(row.on_approve),
        "on_reject": quality_outputs.reject_out(row.on_reject),
        "updated_by": row.updated_by,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


# ── Enrolment ───────────────────────────────────────────────────────────────


def wants_annotation(config: QualityReviewConfig, row: Annotation) -> bool:
    """Only a box drawn on playback. A box drawn into a dataset belongs to the
    Data collection pipeline and keeps its own path."""
    return bool(config.review_annotations) and row.dataset_id is None


def enroll_annotation(db, row: Annotation, config: QualityReviewConfig) -> QualityReview:
    """Queue a manual label for review, in the CALLER'S transaction.

    The frame's clock moves to the review window, from capture. A dataset
    annotation never reaches here (see `wants_annotation`), so there is always
    an expiry to move.
    """
    window = timedelta(minutes=int(config.review_window_minutes or 10080))
    row.expires_at = row.captured_at + window
    row.kept_reason = AWAITING_REASON
    review = QualityReview(
        id=uuid.uuid4(), kind="annotation", annotation_id=row.id,
        camera_slug=row.camera_slug, label=row.class_key,
        occurred_at=row.captured_at, state="pending", revision=1)
    db.add(review)
    return review


def wants_event(config: QualityReviewConfig, activity: str) -> bool:
    if not config.review_ai_events:
        return False
    chosen = list(config.ai_activities or [])
    return not chosen or activity in chosen


def group_key(row: Mapping[str, Any]) -> Optional[str]:
    """What makes two events "the same object": the producer's dedupe key, else
    its track id. None when the producer sent neither, and then nothing folds:
    two events with no identity are not assumed to be one."""
    key = row.get("dedupe_key") or row.get("track_id")
    return str(key)[:128] if key else None


#: When the capture loop first asks the NVR for an event's frame, and how long
#: it waits after each miss. The recording at the event's start is usually on
#: disk within a segment's length; a gap that persists past the last attempt is
#: reported, not retried forever.
#: Advisory-lock namespace for enrolment (the first key of the two-key form).
_ENROL_LOCK = 8406

CAPTURE_SCHEDULE = (timedelta(seconds=30), timedelta(seconds=60), timedelta(minutes=2),
                    timedelta(minutes=5), timedelta(minutes=10), timedelta(minutes=30))


async def enroll_events(db, rows: Iterable[Mapping[str, Any]], slugs: Mapping[Any, str],
                        config: QualityReviewConfig,
                        now: Optional[datetime] = None) -> list[QualityReview]:
    """Reviews for newly INSERTED events, in the CALLER'S transaction.

    A replay or a close is not new work (the caller passes only inserts). Each
    event also passes the volume guard; what it turns away is counted.
    """
    now = now or datetime.now(timezone.utc)
    window = timedelta(minutes=int(config.ai_dedupe_minutes or 0))
    cap = int(config.ai_hourly_cap or 100)
    out: list[QualityReview] = []
    skipped: dict[tuple[str, str], int] = {}
    rows = list(rows)
    # Serialise enrolment per activity across concurrent ingests, so the cap
    # and the repeat check read what the other batch queued. Sorted, so two
    # batches holding the same activities take the locks in the same order.
    for activity in sorted({r["activity"] for r in rows
                            if slugs.get(r["camera_id"]) and wants_event(config, r["activity"])}):
        await db.execute(text("SELECT pg_advisory_xact_lock(:ns, hashtext(:activity))"),
                         {"ns": _ENROL_LOCK, "activity": activity})
    for row in rows:
        slug = slugs.get(row["camera_id"])
        activity = row["activity"]
        if slug is None or not wants_event(config, activity):
            continue
        key = group_key(row)
        started = row["started_at"]
        if key and window:
            # Autoflush puts reviews added earlier in this batch in view too.
            seen = (await db.execute(
                select(QualityReview.id).where(
                    QualityReview.kind == "ai_event",
                    QualityReview.camera_slug == slug,
                    QualityReview.label == activity,
                    QualityReview.group_key == key,
                    QualityReview.occurred_at >= started - window,
                    QualityReview.occurred_at <= started + window).limit(1))).first()
            if seen is not None:
                skipped[(activity, "repeat")] = skipped.get((activity, "repeat"), 0) + 1
                continue
        queued = (await db.execute(
            select(func.count()).select_from(QualityReview).where(
                QualityReview.kind == "ai_event",
                QualityReview.label == activity,
                QualityReview.created_at > now - timedelta(hours=1)))).scalar() or 0
        if queued >= cap:
            skipped[(activity, "over_cap")] = skipped.get((activity, "over_cap"), 0) + 1
            continue
        review = QualityReview(
            id=uuid.uuid4(), kind="ai_event", event_id=row["id"],
            camera_slug=slug, label=activity, group_key=key,
            occurred_at=started, state="pending", revision=1, created_at=now)
        db.add(review)
        db.add(QualityReviewEvidence(review_id=review.id, attempts=0,
                                     next_attempt_at=now + CAPTURE_SCHEDULE[0]))
        out.append(review)
    if skipped:
        hour = now.replace(minute=0, second=0, microsecond=0)
        for (activity, reason), n in skipped.items():
            stmt = pg_insert(QualityReviewSkip.__table__).values(
                hour=hour, activity=activity, reason=reason, count=n)
            await db.execute(stmt.on_conflict_do_update(
                index_elements=["hour", "activity", "reason"],
                set_={"count": QualityReviewSkip.__table__.c.count + n}))
        log.info("quality_review.events_skipped",
                 counts={f"{a}:{r}": n for (a, r), n in skipped.items()})
    return out


async def skipped_summary(db, *, hours: int = 24, now: Optional[datetime] = None) -> dict:
    """How many AI events the volume guard turned away recently, by reason."""
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(hours=hours)).replace(minute=0, second=0, microsecond=0)
    out = {"hours": hours, "repeat": 0, "over_cap": 0}
    for reason, n in (await db.execute(
            select(QualityReviewSkip.reason, func.sum(QualityReviewSkip.count))
            .where(QualityReviewSkip.hour >= since)
            .group_by(QualityReviewSkip.reason))).all():
        out[reason] = int(n or 0)
    return out


async def bump_revision(db, annotation_id: uuid.UUID, *, label: Optional[str] = None) -> None:
    """A pending label changed under the reviewer: their view is now stale."""
    values: dict[str, Any] = {"revision": QualityReview.revision + 1}
    if label is not None:
        values["label"] = label
    await db.execute(
        update(QualityReview)
        .where(QualityReview.annotation_id == annotation_id,
               QualityReview.state == "pending")
        .values(**values))


# ── Deciding ────────────────────────────────────────────────────────────────


class Conflict(Exception):
    """The review was already decided, or changed since the reviewer saw it."""

    def __init__(self, review: QualityReview):
        super().__init__("conflict")
        self.review = review


class NotFound(Exception):
    pass


class Unpublishable(Exception):
    """Approve was asked for a label whose frame no longer exists."""


async def decide(db, review_id: uuid.UUID, *, decision: str, revision: int,
                 reason: Optional[str], actor: str,
                 now: Optional[datetime] = None) -> tuple[QualityReview, bool]:
    """Apply one decision. Returns (review, published).

    `published` is True only when this approval queued the label for the QA
    sink. Raises NotFound, Conflict or Unpublishable; on any of them nothing
    has been written.
    """
    now = now or datetime.now(timezone.utc)
    state = "approved" if decision == "approve" else "rejected"

    current = await db.get(QualityReview, review_id)
    if current is None:
        raise NotFound()

    annotation = None
    if current.kind == "annotation":
        annotation = await db.get(Annotation, current.annotation_id)
        if annotation is None:
            raise NotFound()
        if (decision == "approve" and annotation.expires_at is not None
                and annotation.expires_at <= now):
            raise Unpublishable()

    result = await db.execute(
        update(QualityReview)
        .where(QualityReview.id == review_id,
               QualityReview.state == "pending",
               QualityReview.revision == revision)
        .values(state=state, decided_by=actor, decided_at=now,
                reason=(reason or "").strip() or None,
                revision=QualityReview.revision + 1)
        .returning(QualityReview.id))
    if result.first() is None:
        await db.rollback()
        fresh = await db.get(QualityReview, review_id, populate_existing=True)
        if fresh is None:
            raise NotFound()
        raise Conflict(fresh)

    published = False
    if annotation is not None:
        waiting = annotation.kept_reason == AWAITING_REASON
        if state == "approved":
            sink = await qa_sink.get_config(db)
            already = await db.get(QaPublishOutbox, annotation.id)
            if qa_sink.is_publishable(sink) and already is None:
                # Cleared first so `enqueue` records ITS reason ("Published to
                # QA review") instead of keeping the now-false "awaiting".
                if waiting:
                    annotation.kept_reason = None
                await qa_sink.enqueue(db, annotation, sink)
                published = True
            elif waiting:
                # Nowhere to send it: the frame stays on the review-window
                # clock, and the reason stops claiming it is still waiting.
                annotation.kept_reason = APPROVED_REASON
        elif waiting:
            # Back onto the ordinary clock, measured from capture: rejecting
            # must not extend a frame's life, and a deliberate keep made while
            # it waited is left alone.
            annotation.expires_at = annotation.captured_at + timedelta(
                minutes=settings.annotation_ttl_minutes)
            annotation.kept_reason = None

    # What the settings say this decision sends, in this transaction: the
    # decision and its messages commit together, and a loser above wrote none.
    await quality_outputs.on_decision(db, current, state=state, annotation=annotation,
                                      actor=actor, reason=reason, now=now)
    await db.commit()
    review = await db.get(QualityReview, review_id, populate_existing=True)
    return review, published


# ── Reading ─────────────────────────────────────────────────────────────────


def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def annotation_box(row: Annotation) -> Optional[dict]:
    """The drawn box as fractions of the frame (0..1, top-left origin)."""
    fw, fh = float(row.frame_width or 0), float(row.frame_height or 0)
    if fw <= 0 or fh <= 0:
        return None
    return {"x": row.bbox_x / fw, "y": row.bbox_y / fh,
            "width": row.bbox_w / fw, "height": row.bbox_h / fh}


def event_box(attributes: Optional[Mapping[str, Any]]) -> Optional[dict]:
    """The detector's box, when the activity reported one.

    The analytics service sends `bbox` as normalised `[x1, y1, x2, y2]`. Anything
    else — missing, the wrong length, outside 0..1, inverted — is reported as no
    box rather than guessed at: a box drawn in the wrong place looks exactly
    like a wrong detection.
    """
    raw = (attributes or {}).get("bbox")
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    try:
        x1, y1, x2, y2 = (float(v) for v in raw)
    except (TypeError, ValueError):
        return None
    if not all(0.0 <= v <= 1.0 for v in (x1, y1, x2, y2)) or x2 <= x1 or y2 <= y1:
        return None
    return {"x": x1, "y": y1, "width": x2 - x1, "height": y2 - y1}


def publish_state(review: QualityReview, outbox: Optional[QaPublishOutbox],
                  publishable: bool, *, elsewhere: bool = False) -> dict:
    """What happened AFTER the decision on the legacy QA label feed, kept apart
    from the decision itself.

    An approval is never reported as sent until the outbox row says so.
    `elsewhere`: an approval of this item goes to (or went to) a decision
    output, so "no QA destination" would be untrue; the item's `outputs` say
    where it went instead.
    """
    if review.kind == "ai_event":
        # The legacy QA label feed takes manual labels only. Where an AI
        # event's decision went is the item's `outputs`.
        return {"state": "none"}
    if outbox is not None:
        return {"state": outbox.state, "attempts": outbox.attempts,
                "last_error": outbox.last_error, "sent_at": _iso(outbox.sent_at)}
    if elsewhere:
        return {"state": "none"}
    if review.state == "approved":
        return {"state": "not_published",
                "detail": "No QA destination was configured when this was approved"}
    if review.state == "pending" and not publishable:
        return {"state": "no_destination",
                "detail": "Approving will record the decision; no QA destination is configured"}
    return {"state": "none"}


def shape(review: QualityReview, *, annotation: Optional[Annotation] = None,
          event: Optional[Mapping[str, Any]] = None,
          outbox: Optional[QaPublishOutbox] = None, publishable: bool = False,
          frame_stored: Optional[bool] = None,
          outputs: Optional[list] = None, approve_sends: bool = False) -> dict:
    out = {
        "id": str(review.id),
        "kind": review.kind,
        "camera_slug": review.camera_slug,
        "label": review.label,
        "occurred_at": _iso(review.occurred_at),
        "state": review.state,
        "revision": review.revision,
        "decided_by": review.decided_by,
        "decided_at": _iso(review.decided_at),
        "reason": review.reason,
        "created_at": _iso(review.created_at),
        "box": None,
        "expires_at": None,
        "drawn_by": None,
        "event": None,
        "publish": publish_state(review, outbox, publishable, elsewhere=bool(
            outputs if review.state != "pending" else approve_sends)),
        # AI events only: True once the frame is kept with the review, False
        # while it is still read from the recording. None for manual labels,
        # whose frame was always stored.
        "frame_stored": frame_stored,
        # Per destination, what the decision sent (services/quality/quality_outputs.py),
        # and why it sent nothing where the settings say it would.
        "outputs": outputs or [],
        "output_note": review.output_note,
    }
    if annotation is not None:
        out["box"] = annotation_box(annotation)
        out["expires_at"] = _iso(annotation.expires_at)
        out["drawn_by"] = annotation.created_by
    if event is not None:
        out["box"] = event_box(event.get("attributes"))
        out["expires_at"] = _iso(event.get("expires_at"))
        out["event"] = {
            "zone": event.get("zone"),
            "confidence": event.get("confidence"),
            "object_class": event.get("object_class"),
            "ended_at": _iso(event.get("ended_at")),
            "source": event.get("source"),
        }
    return out


_STATES = ("pending", "approved", "rejected")


def _filters(*, kind: Optional[str], camera: Optional[str], label: Optional[str],
             since: Optional[datetime], until: Optional[datetime]) -> list:
    """Every filter but the state, which the tabs count separately."""
    conds = []
    if kind:
        conds.append(QualityReview.kind == kind)
    if camera:
        conds.append(QualityReview.camera_slug == camera)
    if label:
        conds.append(QualityReview.label == label)
    if since:
        conds.append(QualityReview.occurred_at >= since)
    if until:
        conds.append(QualityReview.occurred_at < until)
    return conds


async def list_reviews(db, *, state: Optional[str], kind: Optional[str],
                       camera: Optional[str], label: Optional[str],
                       limit: int, offset: int,
                       since: Optional[datetime] = None,
                       until: Optional[datetime] = None) -> dict:
    # The state tabs count every OTHER filter, so each tab says how many rows
    # it would show if picked.
    others = _filters(kind=kind, camera=camera, label=label, since=since, until=until)
    conds = others + ([QualityReview.state == state] if state else [])
    where = and_(*conds) if conds else true()

    total = (await db.execute(
        select(func.count()).select_from(QualityReview).where(where))).scalar() or 0
    rows = (await db.execute(
        select(QualityReview).where(where)
        .order_by(QualityReview.occurred_at.desc(), QualityReview.id.desc())
        .limit(limit).offset(offset))).scalars().all()

    counts_q = select(QualityReview.state, func.count()).group_by(QualityReview.state)
    if others:
        counts_q = counts_q.where(and_(*others))
    counts = {s: 0 for s in _STATES}
    for st, n in (await db.execute(counts_q)).all():
        counts[st] = n

    # What the filter dropdowns offer: every camera and label in the queue,
    # not only those on this page.
    cameras = (await db.execute(
        select(QualityReview.camera_slug).distinct()
        .order_by(QualityReview.camera_slug).limit(500))).scalars().all()
    labels = (await db.execute(
        select(QualityReview.label).distinct()
        .order_by(QualityReview.label).limit(500))).scalars().all()

    items = await _attach(db, rows)
    return {"items": items, "total": total, "counts": counts,
            "facets": {"cameras": list(cameras), "labels": list(labels)},
            "skipped": await skipped_summary(db),
            "storage": await storage_usage(db)}


async def _attach(db, reviews: Sequence[QualityReview]) -> list[dict]:
    ann_ids = [r.annotation_id for r in reviews if r.annotation_id]
    ev_ids = [r.event_id for r in reviews if r.event_id]
    annotations = {}
    outboxes = {}
    events = {}
    if ann_ids:
        annotations = {a.id: a for a in (await db.execute(
            select(Annotation).where(Annotation.id.in_(ann_ids)))).scalars().all()}
        outboxes = {o.annotation_id: o for o in (await db.execute(
            select(QaPublishOutbox).where(
                QaPublishOutbox.annotation_id.in_(ann_ids)))).scalars().all()}
    if ev_ids:
        cols = AnalyticsEvent.__table__.c
        events = {r["id"]: r for r in (await db.execute(
            select(cols.id, cols.attributes, cols.expires_at, cols.zone,
                   cols.confidence, cols.object_class, cols.ended_at, cols.source)
            .where(cols.id.in_(ev_ids)))).mappings().all()}
    stored: set = set()
    ai_ids = [r.id for r in reviews if r.kind == "ai_event"]
    if ai_ids:
        stored = set((await db.execute(
            select(QualityReviewEvidence.review_id).where(
                QualityReviewEvidence.review_id.in_(ai_ids),
                QualityReviewEvidence.bytes.isnot(None)))).scalars().all())
    publishable = qa_sink.is_publishable(await qa_sink.get_config(db)) if ann_ids else False
    decided = [r.id for r in reviews if r.state != "pending"]
    outputs = await quality_outputs.status_for(db, decided)
    # Which kinds an approval would be sent somewhere for, right now.
    approve_kinds = {k for o in quality_outputs.approve_out((await get_config(db)).on_approve)
                     for k in o["kinds"]}
    return [shape(r, annotation=annotations.get(r.annotation_id),
                  event=events.get(r.event_id),
                  outbox=outboxes.get(r.annotation_id),
                  publishable=publishable,
                  frame_stored=(r.id in stored) if r.kind == "ai_event" else None,
                  outputs=outputs.get(str(r.id)), approve_sends=r.kind in approve_kinds)
            for r in reviews]


async def get_one(db, review_id: uuid.UUID) -> Optional[dict]:
    row = await db.get(QualityReview, review_id)
    if row is None:
        return None
    return (await _attach(db, [row]))[0]


async def evidence(db, review_id: uuid.UUID) -> tuple[Optional[bytes], str]:
    """The frame to review, and why there is none when there is none.

    A manual label's frame is the stored still it was drawn on. An AI event's
    is the RECORDED frame at the moment it started — never a live frame, which
    would show the scene now and call it the incident. It is served from the
    stored copy when there is one; otherwise the NVR is asked, and a frame got
    that way is stored so the next look does not depend on the recording.
    """
    row = await db.get(QualityReview, review_id)
    if row is None:
        return None, "not_found"
    if row.kind == "annotation":
        blob = await nvr_client.fetch_annotation_image(row.annotation_id.hex)
        return (blob, "ok") if blob else (None, "missing")
    kept = await db.get(QualityReviewEvidence, review_id)
    if kept is not None and kept.reason == "erased":
        # A data-subject erasure took it, and the recording with it.
        return None, "erased"
    if kept is not None and kept.bytes is not None:
        blob = await _read_frame(kept)
        if blob:
            return blob, "ok"
    blob, reason = await nvr_client.fetch_snapshot(row.camera_slug, _iso(row.occurred_at))
    # Kept on first look — unless the size limit removed it, which keeping it
    # again would only undo on the next sweep.
    if blob and not (kept is not None and kept.reason == "limit"):
        await _store_frame(db, review_id, blob, slug=row.camera_slug)
    if blob is None and kept is not None and kept.reason == "limit":
        return None, "limit"
    return blob, reason


async def _store_frame(db, review_id: uuid.UUID, blob: bytes, *, slug: str,
                       now: Optional[datetime] = None) -> bool:
    """Keep one frame: the object first, then the row that points at it.

    Returns False when the object store refused it; the caller treats that as
    a miss and tries again later. An object whose row never lands (a crash in
    between, or an erasure that got there first) is the orphan sweep's.
    """
    now = now or datetime.now(timezone.utc)
    key, inline = None, None
    if object_store.is_configured():
        key = frame_key(slug, review_id)
        try:
            await asyncio.to_thread(object_store.put, key, blob, "image/jpeg")
        except object_store.ObjectStoreError as exc:
            log.warning("quality_review.evidence_store_failed", review_id=str(review_id),
                        error=str(exc)[:300])
            return False
    else:
        inline = blob
    table = QualityReviewEvidence.__table__
    values = {"jpeg": inline, "object_key": key, "bytes": len(blob),
              "next_attempt_at": None, "reason": None, "stored_at": now}
    stmt = pg_insert(table).values(review_id=review_id, attempts=0, **values)
    await db.execute(stmt.on_conflict_do_update(
        index_elements=["review_id"], set_=values,
        # Never over a kept frame, and never back over an erasure.
        where=and_(table.c.bytes.is_(None),
                   func.coalesce(table.c.reason, "") != "erased")))
    await db.commit()
    return True


async def _read_frame(kept: QualityReviewEvidence) -> Optional[bytes]:
    if kept.object_key:
        try:
            return await asyncio.to_thread(object_store.get, kept.object_key)
        except object_store.ObjectStoreError as exc:
            log.warning("quality_review.evidence_read_failed", key=kept.object_key,
                        error=str(exc)[:300])
            return None
    return bytes(kept.jpeg) if kept.jpeg is not None else None


async def capture_due(db, *, now: Optional[datetime] = None, limit: int = 10) -> dict:
    """Fetch the frames that are due from the NVR and keep them. Returns counts.

    Each item is committed on its own, so one slow or failing camera cannot
    hold back the rest. A miss is retried on CAPTURE_SCHEDULE; after the last
    attempt it stops, with the NVR's reason kept, and the page falls back to
    asking the recording (which says the same reason, honestly).
    """
    now = now or datetime.now(timezone.utc)
    due = (await db.execute(
        select(QualityReviewEvidence.review_id, QualityReview.camera_slug,
               QualityReview.occurred_at)
        .join(QualityReview, QualityReview.id == QualityReviewEvidence.review_id)
        .where(QualityReviewEvidence.next_attempt_at.isnot(None),
               QualityReviewEvidence.next_attempt_at <= now,
               QualityReviewEvidence.bytes.is_(None))
        .order_by(QualityReviewEvidence.next_attempt_at)
        .limit(limit))).all()
    counts = {"stored": 0, "retry": 0, "gave_up": 0}
    for review_id, slug, occurred in due:
        blob, reason = await nvr_client.fetch_snapshot(slug, _iso(occurred))
        if blob:
            if await _store_frame(db, review_id, blob, slug=slug, now=now):
                counts["stored"] += 1
                continue
            reason = "store"       # the recording had it; the object store did not
        await db.rollback()
        row = await db.get(QualityReviewEvidence, review_id)
        if row is None:          # the review went (retention) while we asked
            continue
        row.attempts = (row.attempts or 0) + 1
        row.reason = (reason or "empty")[:16]
        if row.attempts < len(CAPTURE_SCHEDULE):
            row.next_attempt_at = now + CAPTURE_SCHEDULE[row.attempts]
            counts["retry"] += 1
        else:
            row.next_attempt_at = None
            counts["gave_up"] += 1
            log.info("quality_review.evidence_gave_up", review_id=str(review_id),
                     reason=row.reason)
        await db.commit()
    return counts


async def capture_loop(interval_s: float = 10.0) -> None:
    """Background task (leader-elected): keep AI events' frames as they become due."""
    import asyncio

    from backend.db import AsyncSessionLocal
    passes = 0
    while True:
        try:
            async with AsyncSessionLocal() as db:
                counts = await capture_due(db)
                # The limit and the orphan sweep every few minutes, not every
                # pass: both read the whole table or bucket listing.
                if passes % 30 == 0:
                    counts["over_limit"] = await enforce_limit(db)
                    counts["orphans"] = await sweep_orphans(db)
            passes += 1
            if any(counts.values()):
                log.info("quality_review.evidence_pass", **counts)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — retried next pass
            log.warning("quality_review.evidence_error", error=str(exc)[:300])
        await asyncio.sleep(interval_s)


# ── Storage: the object store, the size limit, deletion and erasure ─────────
#
# OBJECTS FIRST, ROWS SECOND, as in timelapse.py. A database cascade removes an
# evidence ROW (event retention, a deleted camera or annotation) but never its
# OBJECT, so each path that deletes reviews deletes their objects first, and
# `sweep_orphans` removes any object whose review is gone — a row left pointing
# at nothing reads as "frame unavailable" and is honest; an object left with no
# row is a picture of a person nobody can find, delete or account for.

#: Everything Quality review keeps in the bucket lives under this prefix.
ROOT = "quality"


def frame_key(slug: str, review_id: uuid.UUID) -> str:
    """quality/{slug}/{review id}.jpg — one object per review, so a retry
    overwrites rather than duplicates, and a camera's prefix is its frames."""
    return f"{ROOT}/{slug}/{review_id}.jpg"


async def _delete_objects(keys: Sequence[str]) -> int:
    keys = [k for k in keys if k]
    if not keys or not object_store.is_configured():
        return 0
    return await asyncio.to_thread(object_store.delete_many, keys)


_CONFIGURED_ACTIVITIES = text("""
    WITH configs AS (
        SELECT c.slug, c.analytics_config AS cfg FROM cameras c WHERE c.stage = 'registered'
        UNION ALL
        SELECT c.slug, p.analytics_config FROM ptz_presets p
          JOIN cameras c ON c.id = p.camera_id
         WHERE c.stage = 'registered' AND p.analytics_config IS NOT NULL
    )
    SELECT a->>'type' AS key, count(DISTINCT slug) AS cameras
      FROM configs, jsonb_array_elements(COALESCE(cfg->'activities', '[]'::jsonb)) a
     WHERE COALESCE(a->>'type', '') <> ''
     GROUP BY 1
""")


async def configured_activities(db) -> list[dict]:
    """The activity types configured on at least one camera (or PTZ preset),
    with how many cameras run each: the list "only these activities" chooses
    from.

    NOT THE CATALOG. Administration → Activity types lists what the CPU
    analytics engine can run; AI events also come from DeepStream, whose
    activities (unauthorised_access, idle_person …) are configured on cameras
    but not in that catalog. Ingest refuses an event whose activity is not
    configured on its camera, so this set is exactly what can reach the page.
    The catalog only supplies a readable label where it has one.
    """
    rows = (await db.execute(_CONFIGURED_ACTIVITIES)).all()
    if not rows:
        return []
    from backend.models import AnalyticsActivityType
    labels = dict((await db.execute(
        select(AnalyticsActivityType.key, AnalyticsActivityType.label)
        .where(AnalyticsActivityType.key.in_([r.key for r in rows])))).all())
    out = [{"key": r.key, "label": labels.get(r.key) or None, "cameras": int(r.cameras)}
           for r in rows]
    return sorted(out, key=lambda a: (a["label"] or a["key"]).lower())


async def storage_usage(db) -> dict:
    """What the kept frames weigh, for the page and the limit."""
    row = (await db.execute(
        select(func.coalesce(func.sum(QualityReviewEvidence.bytes), 0), func.count())
        .where(QualityReviewEvidence.bytes.isnot(None)))).first()
    used, frames = row if row is not None else (0, 0)
    config = await get_config(db)
    return {"used_bytes": int(used or 0), "frames": int(frames or 0),
            "max_bytes": int(config.evidence_max_mb or 2048) * 1024 * 1024,
            "object_store": object_store.is_configured()}


async def _forget(db, review_ids: Sequence[uuid.UUID], *, reason: str) -> int:
    """Remove the kept frames of these reviews, keeping the rows with `reason`.

    The row stays so the page can say WHY there is no frame ("erased",
    "limit") instead of showing a gap it cannot explain.
    """
    if not review_ids:
        return 0
    rows = (await db.execute(
        select(QualityReviewEvidence.review_id, QualityReviewEvidence.object_key)
        .where(QualityReviewEvidence.review_id.in_(list(review_ids)),
               QualityReviewEvidence.bytes.isnot(None)))).all()
    await _delete_objects([r.object_key for r in rows])
    await db.execute(
        update(QualityReviewEvidence)
        .where(QualityReviewEvidence.review_id.in_(list(review_ids)))
        .values(jpeg=None, object_key=None, bytes=None, next_attempt_at=None,
                reason=reason))
    await db.commit()
    return len(rows)


async def enforce_limit(db) -> int:
    """Back under `evidence_max_mb`: decided items' frames first, then the
    oldest pending ones. Returns how many frames were removed.

    Decided first because a decided item's frame has done its job; a pending
    one is what a reviewer still needs. Each removal is reported on the item
    ("removed by the storage limit"), never silent.
    """
    usage = await storage_usage(db)
    over = usage["used_bytes"] - usage["max_bytes"]
    if over <= 0:
        return 0
    rows = (await db.execute(
        select(QualityReviewEvidence.review_id, QualityReviewEvidence.bytes)
        .join(QualityReview, QualityReview.id == QualityReviewEvidence.review_id)
        .where(QualityReviewEvidence.bytes.isnot(None))
        .order_by((QualityReview.state == "pending").asc(),
                  QualityReviewEvidence.stored_at.asc())
        .limit(5000))).all()
    chosen, freed = [], 0
    for review_id, size in rows:
        if freed >= over:
            break
        chosen.append(review_id)
        freed += int(size or 0)
    removed = await _forget(db, chosen, reason="limit")
    log.info("quality_review.evidence_limit", removed=removed, freed_bytes=freed)
    return removed


async def sweep_orphans(db, limit: int = 100_000) -> int:
    """Delete objects whose review no longer exists. The backstop for every
    cascade that removed a review without asking (a deleted camera, an
    annotation, event retention that raced a capture)."""
    if not object_store.is_configured():
        return 0
    keys = await asyncio.to_thread(object_store.list_keys, f"{ROOT}/", limit)
    if not keys:
        return 0
    by_id: dict[uuid.UUID, str] = {}
    for key in keys:
        try:
            by_id[uuid.UUID(key.rsplit("/", 1)[-1].removesuffix(".jpg"))] = key
        except ValueError:
            continue
    alive: set = set()
    ids = list(by_id)
    for i in range(0, len(ids), 1000):
        alive |= set((await db.execute(
            select(QualityReviewEvidence.review_id)
            .where(QualityReviewEvidence.review_id.in_(ids[i:i + 1000]),
                   QualityReviewEvidence.object_key.isnot(None)))).scalars().all())
    orphans = [key for rid, key in by_id.items() if rid not in alive]
    # A frame being stored right now has its object before its row; it is
    # spared because its review exists and its evidence row is still pending.
    if orphans:
        pending = set((await db.execute(
            select(QualityReviewEvidence.review_id)
            .where(QualityReviewEvidence.review_id.in_([rid for rid in by_id if rid not in alive]),
                   QualityReviewEvidence.next_attempt_at.isnot(None)))).scalars().all())
        orphans = [key for rid, key in by_id.items() if rid not in alive and rid not in pending]
    removed = await _delete_objects(orphans)
    if removed:
        log.info("quality_review.evidence_orphans_removed", count=removed)
    return removed


async def forget_expiring_events(db) -> int:
    """Before the event retention sweep: delete the objects of every kept frame
    whose event is about to go, since the cascade will take only the rows."""
    rows = (await db.execute(
        select(QualityReviewEvidence.object_key)
        .join(QualityReview, QualityReview.id == QualityReviewEvidence.review_id)
        .join(AnalyticsEvent, AnalyticsEvent.id == QualityReview.event_id)
        .where(AnalyticsEvent.expires_at < func.now(),
               QualityReviewEvidence.object_key.isnot(None)))).scalars().all()
    return await _delete_objects(list(rows))


async def purge_camera(slug: str) -> None:
    """A deleted camera's kept frames. Its reviews go with it by cascade; the
    objects do not, and nothing could reach them after."""
    if not slug or not object_store.is_configured():
        return
    try:
        keys = await asyncio.to_thread(object_store.list_keys, f"{ROOT}/{slug}/", 1_000_000)
        await _delete_objects(keys)
    except Exception as exc:                                   # noqa: BLE001 — the camera delete stands
        log.warning("quality_review.purge_camera_failed", slug=slug, error=str(exc)[:300])


async def erase_range(db, camera_ref: Any, from_dt: datetime, to_dt: datetime) -> Optional[int]:
    """Data-subject erasure: every kept AI-event frame of this camera whose
    event started inside the window. Returns how many frames were deleted, or
    None on failure so the erasure record says "could not erase", not "nothing".
    Failure includes an object the store did not actually delete: the result
    is checked against a listing, not taken from the delete call.

    THE CASCADE DOES NOT COVER THIS. Erasure deletes footage, not AI events, so
    the event — and the review — stay, and the kept frame would outlive the
    footage it was cut from. The review row stays too (it holds no picture);
    its evidence row says `erased`, capture stops, and the page says why there
    is no frame. Manual labels need nothing here: annotation_store.erase_range
    deletes them, and their reviews go with them.
    """
    from backend.models import Camera
    try:
        slug = None
        try:
            cam = await db.get(Camera, uuid.UUID(str(camera_ref)))
            slug = cam.slug if cam is not None else None
        except (ValueError, TypeError):
            slug = str(camera_ref)
        if not slug:
            return 0
        ids = (await db.execute(
            select(QualityReview.id).where(
                QualityReview.kind == "ai_event",
                QualityReview.camera_slug == slug,
                QualityReview.occurred_at >= from_dt,
                QualityReview.occurred_at <= to_dt))).scalars().all()
        if not ids:
            return 0
        # Also stops a capture that has not happened yet: the recording is
        # being erased, and a frame fetched afterwards would be a gap anyway.
        forgotten = await _forget(db, ids, reason="erased")
        # VERIFY, don't trust the delete. `delete_many` logs a refused key and
        # carries on (retention must progress), so its success says nothing
        # here, and the rows above no longer name the objects. Every review's
        # key is known from its id, so list the camera's prefix and fail the
        # erasure if any of them is still there. A retry deletes them again:
        # the keys come from the ids, not from rows this pass already cleared.
        if object_store.is_configured():
            wanted = {frame_key(slug, rid) for rid in ids}
            await _delete_objects(sorted(wanted))
            left = wanted.intersection(await asyncio.to_thread(
                object_store.list_keys, f"{ROOT}/{slug}/", 1_000_000))
            if left:
                log.warning("quality_review.erase_incomplete", camera=slug, left=len(left))
                return None
        return forgotten
    except Exception as exc:                                   # noqa: BLE001
        log.warning("quality_review.erase_failed", camera=str(camera_ref), error=str(exc)[:300])
        return None


# ── Bulk and export ─────────────────────────────────────────────────────────


async def bulk_reject(db, items: Sequence[tuple[uuid.UUID, int]], *,
                      reason: Optional[str], actor: str) -> dict:
    """Reject each item with the same checks as one at a time.

    Every item names the revision the reviewer saw, so an item that changed or
    was decided meanwhile is reported back as a conflict, not overwritten.
    """
    # Plain values, captured as each item is decided: a later item's conflict
    # rolls the session back, which expires every ORM object already loaded,
    # and the caller still needs these for the audit trail.
    done: list[dict] = []
    conflicts: list[str] = []
    missing: list[str] = []
    for review_id, revision in items:
        try:
            review, _ = await decide(db, review_id, decision="reject", revision=revision,
                                     reason=reason, actor=actor)
            done.append({"id": review.id, "camera_slug": review.camera_slug,
                         "kind": review.kind, "label": review.label,
                         "annotation_id": review.annotation_id,
                         "event_id": review.event_id})
        except Conflict:
            conflicts.append(str(review_id))
        except NotFound:
            missing.append(str(review_id))
    return {"rejected": done, "conflicts": conflicts, "missing": missing}


EXPORT_COLUMNS = ("id", "kind", "camera", "label", "occurred_at", "state",
                  "decided_by", "decided_at", "reason", "queued_at")
EXPORT_MAX_ROWS = 50_000


def csv_cell(value: Any) -> str:
    """One cell, safe to open in a spreadsheet.

    `reason` is free text a reviewer typed; a cell starting with = + - @ (or a
    tab/CR) would run as a formula in Excel or LibreOffice, so it gets a
    leading apostrophe, the usual neutraliser.
    """
    text_ = "" if value is None else str(value)
    if text_ and text_[0] in "=+-@\t\r":
        text_ = "'" + text_
    return text_


async def export_rows(db, *, state: Optional[str], kind: Optional[str],
                      camera: Optional[str], label: Optional[str],
                      since: Optional[datetime], until: Optional[datetime]):
    """Rows for the CSV, oldest first, at most EXPORT_MAX_ROWS."""
    conds = _filters(kind=kind, camera=camera, label=label, since=since, until=until)
    if state:
        conds.append(QualityReview.state == state)
    result = await db.execute(
        select(QualityReview).where(and_(*conds) if conds else true())
        .order_by(QualityReview.occurred_at, QualityReview.id)
        .limit(EXPORT_MAX_ROWS))
    for r in result.scalars().all():
        yield [csv_cell(v) for v in (
            r.id, r.kind, r.camera_slug, r.label, _iso(r.occurred_at), r.state,
            r.decided_by, _iso(r.decided_at), r.reason, _iso(r.created_at))]


# ── Retention ───────────────────────────────────────────────────────────────


async def count_pending_for_annotations(db, annotation_ids: Sequence[uuid.UUID]) -> int:
    if not annotation_ids:
        return 0
    return (await db.execute(
        select(func.count()).select_from(QualityReview).where(
            QualityReview.annotation_id.in_(list(annotation_ids)),
            QualityReview.state == "pending"))).scalar() or 0


async def count_pending_expired_events(db) -> int:
    """Pending AI-event reviews whose event the retention sweep is about to drop."""
    return (await db.execute(
        select(func.count()).select_from(QualityReview)
        .join(AnalyticsEvent, AnalyticsEvent.id == QualityReview.event_id)
        .where(QualityReview.state == "pending",
               AnalyticsEvent.expires_at < func.now()))).scalar() or 0


async def note_expired(kind: str, count: int) -> None:
    """Say out loud that items left the queue undecided.

    The rows go by cascade with what they reviewed, so without this an
    unreviewed item simply vanishes. One audit entry per sweep, with the count.
    """
    if not count:
        return
    from backend.services import audit as audit_svc
    log.info("quality_review.expired_undecided", kind=kind, count=count)
    await audit_svc.log_event(action="quality_review.expired", actor_type="service",
                              actor="retention", detail={"kind": kind, "count": count})
