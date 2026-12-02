"""Quality review: a volume guard for AI events, and a stored evidence frame.

Revision ID: 085
Revises: 084

Additive only. Existing reviews get no group key (so they never dedupe
against anything) and no evidence row (so their frame is still fetched from
the recording, as before).
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "085"
down_revision = "084"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("quality_review_config", sa.Column(
        "ai_dedupe_minutes", sa.Integer(), nullable=False, server_default=sa.text("10")))
    op.add_column("quality_review_config", sa.Column(
        "ai_hourly_cap", sa.Integer(), nullable=False, server_default=sa.text("100")))

    op.add_column("quality_reviews", sa.Column("group_key", sa.String(128), nullable=True))
    # The two questions enrolment asks: "is this object already queued?" and
    # "how many of this activity were queued in the last hour?".
    op.create_index("ix_quality_reviews_group", "quality_reviews",
                    ["camera_slug", "label", "group_key", "occurred_at"],
                    postgresql_where=sa.text("group_key IS NOT NULL"))
    op.create_index("ix_quality_reviews_kind_label_created", "quality_reviews",
                    ["kind", "label", "created_at"])

    op.create_table(
        "quality_review_skips",
        sa.Column("hour", sa.DateTime(timezone=True), nullable=False),
        sa.Column("activity", sa.String(64), nullable=False),
        sa.Column("reason", sa.String(16), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.PrimaryKeyConstraint("hour", "activity", "reason"),
        sa.CheckConstraint("reason IN ('repeat', 'over_cap')", name="ck_quality_review_skips_reason"),
    )

    op.create_table(
        "quality_review_evidence",
        sa.Column("review_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("quality_reviews.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("jpeg", sa.LargeBinary(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.String(16), nullable=True),
        sa.Column("stored_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_quality_review_evidence_due", "quality_review_evidence",
                    ["next_attempt_at"], postgresql_where=sa.text("next_attempt_at IS NOT NULL"))


def downgrade():
    op.drop_table("quality_review_evidence")
    op.drop_table("quality_review_skips")
    op.drop_index("ix_quality_reviews_kind_label_created", table_name="quality_reviews")
    op.drop_index("ix_quality_reviews_group", table_name="quality_reviews")
    op.drop_column("quality_reviews", "group_key")
    op.drop_column("quality_review_config", "ai_hourly_cap")
    op.drop_column("quality_review_config", "ai_dedupe_minutes")
