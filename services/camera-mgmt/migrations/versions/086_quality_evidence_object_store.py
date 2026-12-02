"""Quality review evidence in the object store, under a size limit.

Revision ID: 086
Revises: 085

Additive. A kept frame now lives in the appliance's object store (MinIO) with
its key and size on the row; `jpeg` stays for frames already kept in the row
before this revision, and for an appliance with no object store configured.
The limit is MiB of kept frames in total; the default 2048 is about ten
thousand 1080p stills.

DOWNGRADE BRINGS THE FRAMES BACK INTO THE ROW. Before this revision nothing
knew the object store held quality frames, so dropping `object_key` alone
would strand every one of them under `quality/`: no page could show them, and
no erasure, retention or camera delete could remove them, which for an
erasure is a privacy failure, not just leaked disk. So the downgrade copies
each frame back into `jpeg` (where the earlier code keeps and erases it) and
then deletes everything under `quality/`. It checks the store BEFORE changing
anything: an unreachable store, or rows pointing at a store that is no longer
configured, stop the downgrade with the database untouched.
"""
from alembic import op
import sqlalchemy as sa

revision = "086"
down_revision = "085"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("quality_review_config", sa.Column(
        "evidence_max_mb", sa.Integer(), nullable=False, server_default=sa.text("2048")))
    op.add_column("quality_review_evidence", sa.Column("object_key", sa.Text(), nullable=True))
    op.add_column("quality_review_evidence", sa.Column("bytes", sa.Integer(), nullable=True))
    # Frames kept in the row before this revision count toward the limit too.
    op.execute("UPDATE quality_review_evidence SET bytes = length(jpeg) WHERE jpeg IS NOT NULL")
    # The limit sweep removes the oldest kept frames first.
    op.create_index("ix_quality_review_evidence_stored", "quality_review_evidence",
                    ["stored_at"], postgresql_where=sa.text("bytes IS NOT NULL"))


#: Every quality frame lives under this prefix (services/quality_review.ROOT).
#: Repeated, not imported: a migration must keep meaning what it meant when it
#: shipped.
QUALITY_PREFIX = "quality/"


def _frames_back_into_rows() -> None:
    """Copy each stored frame into `jpeg`, then delete every quality object.

    Raises before changing anything when the store cannot be used. A frame
    whose object is already gone keeps no `jpeg`; the earlier code then asks
    the recording, which answers honestly.
    """
    bind = op.get_bind()
    rows = bind.execute(sa.text(
        "SELECT review_id, object_key FROM quality_review_evidence "
        "WHERE object_key IS NOT NULL")).all()

    # The app's own client: it is configured from the same environment the api
    # runs with (HEATMAP_S3_*), which is where these frames were written.
    from backend.services import object_store

    if not object_store.is_configured():
        if rows:
            raise RuntimeError(
                f"{len(rows)} quality frame(s) are in the object store, but no store is "
                "configured here (HEATMAP_S3_ENDPOINT). Downgrading now would strand them "
                "where nothing can erase them. Run the downgrade with the store configured.")
        return

    # Reachable? Listing first means a store that is down stops us here, with
    # nothing changed, rather than halfway through.
    keys = object_store.list_keys(QUALITY_PREFIX, 10_000_000)

    copied = missing = 0
    for review_id, key in rows:
        blob = object_store.get(key)            # ObjectStoreError aborts the downgrade
        if blob is None:
            missing += 1
            continue
        bind.execute(sa.text(
            "UPDATE quality_review_evidence SET jpeg = :jpeg WHERE review_id = :rid"),
            {"jpeg": blob, "rid": review_id})
        copied += 1

    # The whole prefix, not just the referenced keys: an orphan (a frame whose
    # row never landed) is as unreachable to the earlier code as the rest.
    keys = sorted(set(keys) | {k for _, k in rows})
    object_store.delete_many(keys)
    left = set(object_store.list_keys(QUALITY_PREFIX, 10_000_000))
    print(f"086 downgrade: {copied} quality frame(s) moved back into the database, "
          f"{missing} already missing from the store, {len(set(keys) - left)} "
          "object(s) deleted")
    if left:
        # Not raised: the frames are already in the rows, and rolling back now
        # would lose those copies while the deleted objects stay deleted.
        print(f"086 downgrade: WARNING {len(left)} object(s) under {QUALITY_PREFIX!r} could "
              f"not be deleted from bucket {object_store.bucket()!r}; remove them by hand, "
              "since nothing in this revision can reach them")


def downgrade():
    _frames_back_into_rows()
    op.drop_index("ix_quality_review_evidence_stored", table_name="quality_review_evidence")
    op.drop_column("quality_review_evidence", "bytes")
    op.drop_column("quality_review_evidence", "object_key")
    op.drop_column("quality_review_config", "evidence_max_mb")
