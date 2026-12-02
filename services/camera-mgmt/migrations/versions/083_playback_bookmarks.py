"""Personal playback bookmarks with notes.

Revision ID: 083
Revises: 082
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "083"
down_revision = "082"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "playback_bookmarks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner", sa.String(255), nullable=False),
        sa.Column("camera_slug", sa.String(255), sa.ForeignKey("cameras.slug", ondelete="CASCADE"), nullable=False),
        sa.Column("at_epoch", sa.Float(), nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("at_epoch >= 0 AND at_epoch <= 4102444800", name="ck_bookmark_epoch"),
    )
    op.create_index("ix_playback_bookmarks_owner_camera", "playback_bookmarks", ["owner", "camera_slug", "at_epoch"])


def downgrade():
    op.drop_table("playback_bookmarks")
