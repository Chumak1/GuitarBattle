"""Campaign "elite" presentation flag.

Additive on top of ``0038_campaign_access``:

* ``campaigns.is_elite`` — ``FALSE`` for every tower, existing and new. It is
  purely a catalogue hint: the public ``GET /campaigns`` lists elite towers
  first and the admin panel shows an ``ELITE`` badge. Visibility is **not**
  affected: an elite tower is still a draft/test/published tower and follows
  the same ``is_published`` + ``campaign_access`` rules.

The downgrade drops the column only; campaign rows, the publication flag, the
tester list and player progress are left untouched.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0039_campaign_elite"
down_revision = "0038_campaign_access"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "campaigns",
        sa.Column(
            "is_elite",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    op.drop_column("campaigns", "is_elite")
