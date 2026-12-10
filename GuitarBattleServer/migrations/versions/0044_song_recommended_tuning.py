"""Per-song recommended tuning (player-facing hint).

Additive on top of ``0043_duel_dead_notes``:

* ``songs.recommended_tuning`` — nullable ``VARCHAR(64)`` with the tuning the
  song is written for, as a short label the administrator writes ("Standard",
  "Drop D", "DADGAD", ...). A Guitar Pro import fills it from the imported
  chart when it is still empty; a value the administrator already set is never
  overwritten.
* It is only a hint: the chart keeps its own original tuning, and the game
  still fits the chart to the player's tuning and string count.

The downgrade only drops the column; songs, files and results are untouched.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0044_song_recommended_tuning"
down_revision = "0043_duel_dead_notes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "songs",
        sa.Column("recommended_tuning", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("songs", "recommended_tuning")
