"""Campaign publication flag and the tester access list.

Additive on top of ``0037_statistics_excluded``:

* ``campaigns.is_published`` — ``FALSE`` for new towers, so an administrator can
  build a stage list before anybody sees it. Every campaign that already exists
  is **backfilled to TRUE**: the three production towers must keep showing up in
  ``GET /campaigns`` right after the deploy.
* ``campaign_access`` — the accounts allowed to play a *test* tower. A published
  campaign with at least one row is visible only to those accounts; an empty
  list means "everyone" (``status = "published"``). Both foreign keys cascade:
  deleting the tower or the account removes the grant. ``UNIQUE(campaign_id,
  user_id)`` makes the access endpoint idempotent.

The downgrade drops the table and the column only; campaign rows and players are
left untouched.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0038_campaign_access"
down_revision = "0037_statistics_excluded"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "campaigns",
        sa.Column(
            "is_published",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    # Existing towers stay visible: the default above is only for new rows.
    op.execute("UPDATE campaigns SET is_published = TRUE")

    op.create_table(
        "campaign_access",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "campaign_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("campaigns.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "campaign_id", "user_id", name="uq_campaign_access_campaign_user"
        ),
    )
    op.create_index(
        "ix_campaign_access_campaign_id", "campaign_access", ["campaign_id"]
    )
    op.create_index("ix_campaign_access_user_id", "campaign_access", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_campaign_access_user_id", table_name="campaign_access")
    op.drop_index("ix_campaign_access_campaign_id", table_name="campaign_access")
    op.drop_table("campaign_access")
    op.drop_column("campaigns", "is_published")
