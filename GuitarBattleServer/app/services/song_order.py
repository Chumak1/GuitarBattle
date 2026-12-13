"""Catalogue ordering of songs, shared by every list that shows them.

The Practice catalogue in the game is the desktop client's
``refreshOnlineCatalog``: it appends the ``GET /api/v1/songs`` items in the
order the API returns them. That order is therefore the game's order, and the
administrator controls it with ``songs.sort_order`` (see
``PUT /admin/songs/order``).

Both the player list and the admin list use :data:`SONG_ORDER` so they can
never disagree:

* ``sort_order`` ascending — the explicit position;
* ``created_at`` ascending — the historical order, and the tie-break for the
  "unset" ``0`` default (see the ``Song.sort_order`` docstring);
* ``id`` ascending — a stable last resort so pagination is deterministic.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.song import Song

#: ``ORDER BY`` clause of the catalogue order.
SONG_ORDER = (Song.sort_order.asc(), Song.created_at.asc(), Song.id.asc())


def next_sort_order(db: Session) -> int:
    """Position for a song the admin creates: after every stored song.

    ``max(sort_order) + 1`` keeps a new song at the end of the catalogue without
    renaming anything, so an existing hand-made order is preserved. Two creates
    racing each other may land on the same value; the tie is resolved by
    ``created_at``/``id`` and the next ``PUT /admin/songs/order`` normalises it.
    """
    highest = db.scalar(select(Song.sort_order).order_by(Song.sort_order.desc()).limit(1))
    return int(highest or 0) + 1
