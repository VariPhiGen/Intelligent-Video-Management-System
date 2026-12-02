"""Quality review: what a decision sends (docs/features/qa-event-review-decision-outputs.md).

Revision ID: 087
Revises: 086

Additive:
  * `quality_review_config.on_approve` (a list of {destination_id, format,
    kinds}) and `on_reject` ({enabled, destination_id, kinds}). Empty means
    a decision sends nothing, which is what every appliance did before.
  * `quality_reviews.output_note`: why a decision sent nothing where the
    settings say it would ("no Label Studio project for this label"), kept on
    the item because nothing else records a message that was never written.
  * `labelstudio` as an Event integrations destination kind.
  * An index to find a review's outbox rows by subject, only over the two
    decision types so it costs nothing on the AI-event firehose.

DOWNGRADE deletes Label Studio destinations (the old CHECK cannot hold them;
their deliveries cascade) and the decision messages still in the outbox.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "087"
down_revision = "086"
branch_labels = None
depends_on = None

_OLD = "kind IN ('webhook','telegram','slack','kafka','email','sftp')"
_NEW = "kind IN ('webhook','telegram','slack','kafka','email','sftp','labelstudio')"
_TYPES = "type IN ('quality.approved', 'quality.rejected')"


def upgrade():
    op.add_column("quality_review_config", sa.Column(
        "on_approve", postgresql.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")))
    op.add_column("quality_review_config", sa.Column(
        "on_reject", postgresql.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.add_column("quality_reviews", sa.Column("output_note", sa.Text(), nullable=True))
    op.drop_constraint("event_destinations_kind_check", "event_destinations", type_="check")
    op.create_check_constraint("event_destinations_kind_check", "event_destinations", _NEW)
    op.create_index("ix_event_outbox_quality_subject", "event_outbox", ["subject_id"],
                    postgresql_where=sa.text(_TYPES))


def downgrade():
    op.drop_index("ix_event_outbox_quality_subject", table_name="event_outbox")
    op.execute(f"DELETE FROM event_outbox WHERE {_TYPES}")
    op.execute("DELETE FROM event_destinations WHERE kind = 'labelstudio'")
    op.drop_constraint("event_destinations_kind_check", "event_destinations", type_="check")
    op.create_check_constraint("event_destinations_kind_check", "event_destinations", _OLD)
    op.drop_column("quality_reviews", "output_note")
    op.drop_column("quality_review_config", "on_reject")
    op.drop_column("quality_review_config", "on_approve")
