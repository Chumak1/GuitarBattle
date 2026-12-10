"""Dead notes are skipped by duels (and therefore by online matches).

Additive on top of ``0042_song_charts``:

* ``duel_matches.dead_note_indices`` - chart indices of dead notes accepted at
  match creation. The index space is unchanged (``note_count`` still covers
  every written note, including dead ones), so a running match keeps the same
  ``note_index`` numbering the client already uses. Resolution skips these
  indices: no exchange, no miss, no damage and no combo effect for either side.

Existing matches get the empty default, which is exactly the previous
behaviour for the charts they were frozen with. The downgrade only drops the
column; matches, events and results are untouched.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0043_duel_dead_notes"
down_revision = "0042_song_charts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "duel_matches",
        sa.Column(
            "dead_note_indices",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
    )


def downgrade() -> None:
    op.drop_column("duel_matches", "dead_note_indices")
