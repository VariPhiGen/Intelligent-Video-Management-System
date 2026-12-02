"""Quality review queue for manual labels and AI events.

Revision ID: 084
Revises: 083
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "084"
down_revision = "083"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "quality_review_config",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("review_annotations", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("review_ai_events", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("ai_activities", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("review_window_minutes", sa.Integer(), nullable=False, server_default=sa.text("10080")),
        sa.Column("updated_by", sa.String(255), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "quality_reviews",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("annotation_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("annotations.id", ondelete="CASCADE"), nullable=True, unique=True),
        sa.Column("event_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("analytics_events.id", ondelete="CASCADE"), nullable=True, unique=True),
        sa.Column("camera_slug", sa.String(255), nullable=False),
        sa.Column("label", sa.String(64), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("revision", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("decided_by", sa.String(255), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "(kind = 'annotation' AND annotation_id IS NOT NULL AND event_id IS NULL)"
            " OR (kind = 'ai_event' AND event_id IS NOT NULL AND annotation_id IS NULL)",
            name="ck_quality_reviews_target"),
        sa.CheckConstraint("state IN ('pending', 'approved', 'rejected')",
                           name="ck_quality_reviews_state"),
    )
    op.create_index("ix_quality_reviews_state_occurred", "quality_reviews",
                    ["state", sa.text("occurred_at DESC")])


def downgrade():
    op.drop_table("quality_reviews")
    op.drop_table("quality_review_config")
