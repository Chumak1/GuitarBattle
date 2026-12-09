"""Per-song audio mode: four stems or one instrumental MP3.

Additive on top of ``0040_song_access``:

* ``songs.audio_mode`` - ``'stems'`` (the default, and the value every existing
  song gets) or ``'instrumental'``. The administrator picks it explicitly in the
  song editor; the server never infers it from the uploaded files.
* ``stems`` keeps the historical publication rule: MIDI + drums + bass + guitar
  + others.
* ``instrumental`` requires MIDI + one ``song_files.role = 'instrumental'`` MP3.

Neither value changes visibility. The check constraint duplicates the Pydantic
validation so a manual SQL update cannot store a third mode.

The downgrade only drops the column; files, songs and results are untouched.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0041_song_audio_mode"
down_revision = "0040_song_access"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "songs",
        sa.Column(
            "audio_mode",
            sa.String(length=16),
            nullable=False,
            server_default="stems",
        ),
    )
    op.create_check_constraint(
        "ck_songs_audio_mode",
        "songs",
        "audio_mode IN ('stems', 'instrumental')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_songs_audio_mode", "songs", type_="check")
    op.drop_column("songs", "audio_mode")
