"""Practice catalogue order: ``songs.sort_order``.

Additive on top of ``0044_song_recommended_tuning``:

* ``songs.sort_order`` — ``INTEGER NOT NULL DEFAULT 0``. The administrator
  assigns it with ``PUT /admin/songs/order`` (dense ``0..n-1`` in one
  transaction) and both catalogue lists — ``GET /songs`` for the game and
  ``GET /admin/songs`` for the panel — sort by
  ``(sort_order, created_at, id)``.
* ``0`` is the "unset" default, not a position: a song written outside the admin
  API (script, raw SQL, a future import) keeps ``0`` and sorts **before** the
  songs that were given a position, with ``created_at`` and then ``id`` breaking
  the tie. The admin API never leaves a song there: ``POST /admin/songs``
  appends as ``max + 1``.
* Existing rows are backfilled to ``0..n-1`` by ``created_at, id``, so the
  catalogue starts in creation order instead of alphabetically — a stable base
  the administrator edits from, without any row landing on the "unset" value.

The downgrade only drops the column; songs, files, charts and results are
untouched.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0045_song_sort_order"
down_revision = "0044_song_recommended_tuning"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "songs",
        sa.Column(
            "sort_order",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    # Stable, sensible base order for the rows that already exist. One statement,
    # so the backfill and the DDL above are in the same transaction.
    op.execute(
        sa.text(
            """
            WITH ranked AS (
                SELECT id, row_number() OVER (ORDER BY created_at, id) - 1 AS position
                FROM songs
            )
            UPDATE songs
            SET sort_order = ranked.position
            FROM ranked
            WHERE songs.id = ranked.id
            """
        )
    )


def downgrade() -> None:
    op.drop_column("songs", "sort_order")
