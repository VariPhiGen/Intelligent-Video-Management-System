"""Quality review rules that need no database: what is enrolled, where the box
goes, and what the page is told happened after a decision.

The box tests matter most. A box drawn in the wrong place does not look like a
bug; it looks like a bad detection, and a reviewer rejects a correct one.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.models import Annotation, QualityConfigBody, QualityReview, QualityReviewConfig
from backend.services.quality import quality_review as qr

T0 = datetime(2026, 11, 12, 8, 0, tzinfo=timezone.utc)


def _config(**over):
    values = dict(id=1, review_annotations=True, review_ai_events=True,
                  ai_activities=[], review_window_minutes=10080)
    values.update(over)
    return QualityReviewConfig(**values)


def _annotation(**over):
    values = dict(id=uuid.uuid4(), camera_slug="gate-a1b2", class_key="no_helmet",
                  captured_at=T0, bbox_x=480.0, bbox_y=270.0, bbox_w=192.0, bbox_h=216.0,
                  frame_width=1920, frame_height=1080, image_path="x.jpg",
                  dataset_id=None, expires_at=T0 + timedelta(days=2), kept_reason=None,
                  created_by="op1")
    values.update(over)
    return Annotation(**values)


# ── What is enrolled ─────────────────────────────────────────────────────────


def test_a_playback_label_is_enrolled_only_when_the_switch_is_on():
    assert qr.wants_annotation(_config(), _annotation())
    assert not qr.wants_annotation(_config(review_annotations=False), _annotation())


def test_a_dataset_label_keeps_the_data_collection_path():
    assert not qr.wants_annotation(_config(), _annotation(dataset_id=7))


def test_enrolment_moves_the_frame_onto_the_review_window_from_capture():
    db = SimpleNamespace(added=[], add=lambda o: db.added.append(o))
    row = _annotation()
    review = qr.enroll_annotation(db, row, _config(review_window_minutes=4320))
    assert row.expires_at == T0 + timedelta(days=3)
    assert row.kept_reason == qr.AWAITING_REASON
    assert db.added == [review]
    assert (review.kind, review.annotation_id, review.event_id) == ("annotation", row.id, None)
    assert (review.state, review.revision, review.label) == ("pending", 1, "no_helmet")


@pytest.mark.parametrize("activities,activity,expected", [
    ([], "loitering", True),
    (["no_helmet"], "no_helmet", True),
    (["no_helmet"], "loitering", False),
])
def test_the_activity_list_narrows_ai_events(activities, activity, expected):
    assert qr.wants_event(_config(ai_activities=activities), activity) is expected


def test_ai_events_need_their_own_switch():
    assert not qr.wants_event(_config(review_ai_events=False), "no_helmet")


# Which events count as "the same object" for the volume guard. That a known
# camera and a fresh insert are required, and what the guard does with the key,
# is in test_quality_review_db.py: enrolment queries the queue.


@pytest.mark.parametrize("row,expected", [
    ({"dedupe_key": "door-3", "track_id": "7"}, "door-3"),
    ({"dedupe_key": None, "track_id": "7"}, "7"),
    ({"track_id": 12}, "12"),
    ({}, None),
    ({"dedupe_key": "", "track_id": None}, None),
    ({"dedupe_key": "k" * 200}, "k" * 128),
])
def test_the_group_key_is_the_dedupe_key_else_the_track(row, expected):
    assert qr.group_key(row) == expected


@pytest.mark.parametrize("value,expected", [
    ("=SUM(A1)", "'=SUM(A1)"),
    ("+1", "'+1"),
    ("-2", "'-2"),
    ("@cmd", "'@cmd"),
    ("\tx", "'\tx"),
    ("hard hat missing", "hard hat missing"),
    (None, ""),
    (3, "3"),
])
def test_export_cells_never_run_as_spreadsheet_formulas(value, expected):
    assert qr.csv_cell(value) == expected


# ── Where the box goes ───────────────────────────────────────────────────────


def test_a_drawn_box_becomes_fractions_of_its_own_frame():
    assert qr.annotation_box(_annotation()) == pytest.approx(
        {"x": 0.25, "y": 0.25, "width": 0.1, "height": 0.2})


def test_a_frame_with_no_size_has_no_box_rather_than_a_guess():
    assert qr.annotation_box(_annotation(frame_width=0)) is None


def test_the_detectors_xyxy_box_becomes_xywh():
    assert qr.event_box({"bbox": [0.1, 0.2, 0.4, 0.6]}) == pytest.approx(
        {"x": 0.1, "y": 0.2, "width": 0.3, "height": 0.4})


@pytest.mark.parametrize("attributes", [
    None, {}, {"bbox": None}, {"bbox": [0.1, 0.2, 0.3]},
    {"bbox": [10, 20, 30, 40]},          # pixels, not fractions
    {"bbox": [0.5, 0.2, 0.4, 0.6]},      # inverted
    {"bbox": ["a", 0.2, 0.4, 0.6]},
])
def test_anything_but_a_valid_normalised_box_is_no_box(attributes):
    assert qr.event_box(attributes) is None


# ── What the page is told ────────────────────────────────────────────────────


def _review(**over):
    values = dict(id=uuid.uuid4(), kind="annotation", annotation_id=uuid.uuid4(),
                  event_id=None, camera_slug="gate-a1b2", label="no_helmet",
                  occurred_at=T0, state="pending", revision=1)
    values.update(over)
    return QualityReview(**values)


def test_an_approval_with_no_destination_says_not_published():
    assert qr.publish_state(_review(state="approved"), None, False)["state"] == "not_published"


def test_a_pending_label_warns_when_approval_will_go_nowhere():
    assert qr.publish_state(_review(), None, False)["state"] == "no_destination"
    assert qr.publish_state(_review(), None, True)["state"] == "none"


def test_the_publish_line_follows_the_outbox_not_the_decision():
    outbox = SimpleNamespace(state="failed", attempts=3, last_error="broker down", sent_at=None)
    out = qr.publish_state(_review(state="approved"), outbox, True)
    assert out == {"state": "failed", "attempts": 3, "last_error": "broker down", "sent_at": None}


def test_an_ai_event_is_never_reported_as_sent():
    out = qr.publish_state(_review(kind="ai_event", annotation_id=None,
                                   event_id=uuid.uuid4(), state="approved"), None, True)
    assert out["state"] == "none"


# ── The settings body ────────────────────────────────────────────────────────


def test_activity_keys_are_trimmed_and_deduplicated():
    body = QualityConfigBody(ai_activities=[" no_helmet", "no_helmet ", "loitering"])
    assert body.ai_activities == ["no_helmet", "loitering"]


def test_a_kept_frame_has_one_object_per_review_under_its_camera():
    rid = uuid.UUID("12345678-1234-5678-1234-567812345678")
    assert qr.frame_key("gate-a1b2", rid) == f"quality/gate-a1b2/{rid}.jpg"
