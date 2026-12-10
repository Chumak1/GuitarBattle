"""Song chart: the source of truth for tabs, techniques and scoring.

Additive on top of ``0041_song_audio_mode``. A chart is the annotated
tablature of a song (string, fret, start, duration, hammer-on/pull-off, slide,
dead note, bend). MIDI stays the audio backing.

* One row per song (``song_id`` is the primary key), so a song has exactly one
  published chart version.
* ``revision`` is bumped on every editor save; clients cache by
  ``songs.version`` + ``revision``.
* ``data`` is the validated JSON document (``ffchart``, versioned by the
  ``format`` field).
* ``source`` records where the current chart came from: ``guitar_pro``,
  ``midi`` or ``manual``.

Deleting a song removes its chart. The downgrade only drops the table; songs,
files and results are untouched.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0042_song_charts"
down_revision = "0041_song_audio_mode"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "song_charts",
        sa.Column(
            "song_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("songs.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "source",
            sa.String(length=32),
            nullable=False,
            server_default="manual",
        ),
        sa.Column("data", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )


def downgrade() -> None:
    op.drop_table("song_charts")
