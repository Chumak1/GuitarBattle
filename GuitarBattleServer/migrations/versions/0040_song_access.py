"""Per-song tester access list (a "test" song).

Additive on top of ``0039_campaign_elite`` and modelled exactly on
``0038_campaign_access``:

* ``song_access`` lists the accounts allowed to see a published song before it
  is handed to everybody. ``songs.is_published`` already exists, so this
  migration only creates the table.
* A published song with at least one row is visible only to those accounts
  (``status = "test"``); an empty list means the song is public
  (``status = "published"``). An unpublished song is a draft, admin-only.
* Existing data is untouched: the table starts empty, therefore every song
  that is published today stays public and every draft stays a draft.
* Both foreign keys cascade: deleting a song or an account (``DELETE
  /admin/users/{id}``) removes the grant. ``UNIQUE(song_id, user_id)`` makes
  the access endpoint idempotent.

The downgrade drops the table only; songs, files and player results are left
untouched.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0040_song_access"
down_revision = "0039_campaign_elite"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "song_access",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "song_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("songs.id", ondelete="CASCADE"),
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
        sa.UniqueConstraint("song_id", "user_id", name="uq_song_access_song_user"),
    )
    op.create_index("ix_song_access_song_id", "song_access", ["song_id"])
    op.create_index("ix_song_access_user_id", "song_access", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_song_access_user_id", table_name="song_access")
    op.drop_index("ix_song_access_song_id", table_name="song_access")
    op.drop_table("song_access")
