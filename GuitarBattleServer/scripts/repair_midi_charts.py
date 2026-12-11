"""Repair every stored MIDI chart that still sits on one string.

The first MIDI seeds wrote every note on the high string (``string = 0``); the
desktop client then ignores the stored strings and draws the whole song on one
row.  The chart endpoints already heal such a chart on read
(``repair_stored_midi_chart``); this script does the same for every stored chart
in one pass, so old songs are fixed without waiting for traffic.

Usage, inside the API container (where the database is reachable):

    docker compose exec -T api python scripts/repair_midi_charts.py
    docker compose exec -T api python scripts/repair_midi_charts.py --dry-run

What it touches:

* only ``source == "midi"`` charts;
* only charts whose **every** note is still on string 0;
* a chart that is already spread, or a Guitar Pro chart, is never touched.

The repair is stored through the same helper the endpoints use: the positions
are rebuilt from the stored pitches with the seed's fingering, the chart
revision and the song version go up by one and the MIDI backing is regenerated
from the same pitches.  The pass is idempotent — a second run reports
``changed: 0``.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

from sqlalchemy import select

# The script runs from ``/app/scripts`` inside the image: the application
# package lives one level up.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database import SessionLocal  # noqa: E402
from app.models.song import Song  # noqa: E402
from app.models.song_chart import SongChart  # noqa: E402
from app.services.song_chart import (  # noqa: E402
    SOURCE_MIDI,
    midi_chart_is_unplaced,
    repair_stored_midi_chart,
    reposition_midi_chart,
)


def string_histogram(chart: dict) -> dict[int, int]:
    """``string -> note count``, sorted by string."""
    counts = Counter(
        int(note.get("string") or 0) for note in (chart.get("notes") or [])
    )
    return dict(sorted(counts.items()))


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Re-finger stored MIDI charts that are all on one string."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report what would change without storing anything",
    )
    args = parser.parse_args()

    db = SessionLocal()
    checked = 0
    changed = 0
    try:
        records = db.scalars(
            select(SongChart).where(SongChart.source == SOURCE_MIDI)
        ).all()
        for record in records:
            song = db.get(Song, record.song_id)
            if song is None:
                continue
            checked += 1
            data = record.data or {}
            if not midi_chart_is_unplaced(data):
                continue  # already spread: leave it alone
            before = string_histogram(data)
            if args.dry_run:
                after = string_histogram(reposition_midi_chart(data))
            else:
                updated = repair_stored_midi_chart(db, song, record)
                after = string_histogram(updated.data or {})
            if after == before:
                continue
            changed += 1
            print(
                f"- {song.title!r} ({song.slug}) notes={len(data.get('notes') or [])}"
                f" {before} -> {after}"
            )
        suffix = " (dry run)" if args.dry_run else ""
        print(f"midi charts checked: {checked}, changed: {changed}{suffix}")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
