"""Guitar Pro 4 (``.gp4``) import — the ``Mystery 666`` regression.

``02 SHREZZERS Mystery 666.gp4`` (Dropped D, 145 bpm, 4/4) is the file behind
the "notes are missing / extra notes appeared" report.  The track is a single
voice, but a sustained note is re-written as a **tie head every time the chord
around it changes**: bar 2 holds D10 from 4.0 to 8.0 with tie heads at 6.0,
6.5, 7.0, 7.5 and 7.75 while G9/B8/e0 play in between.  Requiring a tie head to
start exactly where the previous note ends turned those heads into extra
attacks and left the sustained note short.

The real-file test is read-only and skipped when the song is not on the
machine; the synthetic tests below build a minimal ``.gp4`` with PyGuitarPro and
cover the same shapes without it.  PyGuitarPro's GP3/4/5 writer always stores a
tie note with fret 0 (a tie there only references the previous note), so an
*orphaned* tie can only be written as GPIF — that case is covered by
``test_guitar_pro_techniques.py`` along with the rest of the GP5 tie cases.
"""
from __future__ import annotations

import io
import os
from collections import Counter

import guitarpro
import pytest

from app.services.guitar_pro import parse_guitar_pro_document

#: The real file the report was made from (read-only, never modified).
REAL_GP4 = r"D:\YandexDisk\FretFight\Songs\Shrezzers\02 SHREZZERS Mystery 666.gp4"

#: Chart order of Dropped D (highest string first).
DROP_D = [64, 59, 55, 50, 45, 38]


def _song(measures: int = 3) -> guitarpro.Song:
    song = guitarpro.Song()
    song.tempo = 145
    track = song.tracks[0]
    track.name = "Lead"
    track.strings = [
        guitarpro.GuitarString(index + 1, value)
        for index, value in enumerate(DROP_D)
    ]
    for _ in range(measures - 1):
        song.newMeasure()
    return song


def _beat(voice, value, *notes, rest: bool = False):
    """Add one beat; ``notes`` are ``(string, fret, note_type)`` tuples."""
    item = guitarpro.Beat(voice)
    item.status = guitarpro.BeatStatus.rest if rest else guitarpro.BeatStatus.normal
    item.duration = guitarpro.Duration(value)
    for string, fret, note_type in notes:
        item.notes.append(
            guitarpro.Note(item, value=fret, string=string, type=note_type)
        )
    voice.beats.append(item)
    return item


def _gp4(song: guitarpro.Song) -> bytes:
    return _write(song, (4, 0, 6))


def _write(song: guitarpro.Song, version: tuple[int, int, int]) -> bytes:
    buffer = io.BytesIO()
    guitarpro.write(song, buffer, version=version)
    return buffer.getvalue()


def _dump(document) -> list[tuple[float, int, int, float]]:
    return sorted(
        (round(note.start_beat, 3), note.string, note.fret,
         round(note.duration_beats, 3))
        for note in document.notes
    )


# ---------------------------------------------------------------------------
# The real file (read-only)
# ---------------------------------------------------------------------------
needs_real_file = pytest.mark.skipif(
    not os.path.exists(REAL_GP4),
    reason="the Mystery 666 .gp4 is not available on this machine",
)


@needs_real_file
def test_real_gp4_bar_two_matches_guitar_pro():
    """Bar 2: every written head is kept — 6 attacks and 16 tie heads."""
    data = open(REAL_GP4, "rb").read()
    document = parse_guitar_pro_document(data, "mystery.gp4")

    assert len(document.notes) == 2622
    assert sum(1 for note in document.notes if note.tied) == 936
    assert document.tuning == DROP_D
    assert document.bpm == pytest.approx(145.0)

    bar_two = [
        (round(note.start_beat, 3), note.string, note.fret,
         round(note.duration_beats, 3), note.tied)
        for note in document.notes
        if 4.0 <= note.start_beat < 8.0
    ]
    assert sorted(bar_two) == [
        (4.0, 3, 10, 0.5, False),
        (4.5, 2, 9, 0.5, False),
        (5.0, 1, 8, 0.5, False),
        (5.5, 0, 0, 0.5, False),
        (5.5, 1, 8, 0.5, True),
        (6.0, 0, 0, 0.5, True),
        (6.0, 1, 8, 0.5, True),
        (6.0, 2, 9, 0.5, True),
        (6.0, 3, 10, 0.5, True),
        (6.5, 1, 8, 0.5, False),
        (6.5, 3, 10, 0.5, True),
        (7.0, 1, 8, 0.5, True),
        (7.0, 2, 9, 0.5, True),
        (7.0, 3, 10, 0.5, True),
        (7.5, 0, 0, 0.25, True),
        (7.5, 1, 8, 0.25, True),
        (7.5, 2, 9, 0.25, False),
        (7.5, 3, 10, 0.25, True),
        (7.75, 0, 0, 0.25, True),
        (7.75, 1, 8, 0.25, True),
        (7.75, 2, 9, 0.25, True),
        (7.75, 3, 10, 0.25, True),
    ]
    # Six attacks, sixteen tie heads: the two counts Guitar Pro prints.
    assert sum(1 for row in bar_two if not row[4]) == 6
    assert sum(1 for row in bar_two if row[4]) == 16


@needs_real_file
def test_real_gp4_keeps_every_written_note():
    """Nothing is merged away or duplicated: one chart note per file note."""
    data = open(REAL_GP4, "rb").read()
    document = parse_guitar_pro_document(data, "mystery.gp4")

    counts = Counter(int(note.start_beat // 4) + 1 for note in document.notes)
    assert [counts[bar] for bar in range(1, 9)] == [0, 22, 3, 6, 9, 10, 12, 10]


@needs_real_file
def test_real_gp4_markers_become_the_techniques_guitar_pro_shows():
    data = open(REAL_GP4, "rb").read()
    document = parse_guitar_pro_document(data, "mystery.gp4")

    techniques = Counter(note.technique for note in document.notes)
    # The file has slide markers only (no hammer/pull-off flags at all), so the
    # importer must not invent legato: 66 slide markers collapse into 34 pairs.
    assert techniques["hammer_on"] == 0
    assert techniques["pull_off"] == 0
    assert techniques["slide"] == 34
    assert techniques["dead"] == 500
    # A tie head is not drawn, so no gesture may live on one.
    assert not any(note.tied and note.technique != "none" for note in document.notes)
    # (7)/9 in bar 4: the G7 attack at 11.5 is held through the tie head at 12.0
    # and slides into the G9 at 12.25 on the same string.
    slide = next(
        note
        for note in document.notes
        if note.technique == "slide" and note.start_beat == pytest.approx(11.5)
    )
    assert (slide.string, slide.fret) == (2, 7)
    assert slide.slide_target_fret == 9
    assert slide.tied is False


# ---------------------------------------------------------------------------
# Synthetic .gp4 files
# ---------------------------------------------------------------------------
def test_gp4_tie_head_is_kept_with_the_flag():
    """A tie head is a written note with ``tied`` set, not a merge."""
    song = _song()
    voice = song.tracks[0].measures[1].voices[0]
    _beat(voice, guitarpro.Duration.eighth, (4, 10, guitarpro.NoteType.normal))
    _beat(voice, guitarpro.Duration.eighth, (3, 9, guitarpro.NoteType.normal))
    _beat(voice, guitarpro.Duration.eighth, (4, 10, guitarpro.NoteType.tie))
    _beat(voice, guitarpro.Duration.eighth, (4, 10, guitarpro.NoteType.tie))

    document = parse_guitar_pro_document(_gp4(song), "tie.gp4")

    rows = [(round(n.start_beat, 3), n.string, round(n.duration_beats, 3), n.tied)
            for n in document.notes]
    assert sorted(rows) == [
        (4.0, 3, 0.5, False),   # D10 attack
        (4.5, 2, 0.5, False),   # G9 attack
        (5.0, 3, 0.5, True),    # D10 tie head
        (5.5, 3, 0.5, True),    # D10 tie head
    ]
    # The origin keeps its own written duration: nothing is stretched.
    origin = next(note for note in document.notes if not note.tied and note.string == 3)
    assert origin.duration_beats == 0.5


def test_gp5_tie_never_extends_a_later_attack():
    """Only earlier attacks of the same pitch can be continued by a tie head."""
    song = _song()
    voice = song.tracks[0].measures[1].voices[0]
    _beat(voice, guitarpro.Duration.eighth, (4, 10, guitarpro.NoteType.normal))
    _beat(voice, guitarpro.Duration.eighth, (4, 8, guitarpro.NoteType.normal))

    document = parse_guitar_pro_document(_write(song, (5, 1, 0)), "later.gp5")

    # Two independent attacks: the second one is a different pitch, so the
    # first cannot absorb it.
    assert _dump(document) == [
        (4.0, 3, 10, 0.5),
        (4.5, 3, 8, 0.5),
    ]


def test_gp5_both_voices_use_their_own_start_positions():
    """Voice 2 may begin later in the bar; its beats are placed by ``start``.

    PyGuitarPro's GP4 writer emits one voice only, so the two-voice shapes are
    written as GP5 (the legacy reader is shared by GP3/4/5).
    """
    song = _song()
    measure = song.tracks[0].measures[1]
    upper = measure.voices[0]
    lower = measure.voices[1]

    for fret in (9, 8, 0, 9):
        _beat(upper, guitarpro.Duration.quarter, (3, fret, guitarpro.NoteType.normal))
    # Voice 2: a half rest, then a half note on the D string.
    _beat(lower, guitarpro.Duration.half, rest=True)
    _beat(lower, guitarpro.Duration.half, (4, 10, guitarpro.NoteType.normal))

    document = parse_guitar_pro_document(
        _write(song, (5, 1, 0)), "voices.gp5"
    )

    rows = _dump(document)
    # The upper voice keeps the bar positions, the lower note starts at 6.0.
    assert [row[:3] for row in rows] == [
        (4.0, 2, 9),
        (5.0, 2, 8),
        (6.0, 2, 0),
        (6.0, 3, 10),
        (7.0, 2, 9),
    ]


def test_gp5_dyad_on_one_beat_is_simultaneous():
    """Two voices striking at the same beat stay simultaneous."""
    song = _song()
    measure = song.tracks[0].measures[1]
    _beat(measure.voices[0], guitarpro.Duration.quarter, (3, 9, guitarpro.NoteType.normal))
    _beat(measure.voices[1], guitarpro.Duration.quarter, (4, 10, guitarpro.NoteType.normal))

    document = parse_guitar_pro_document(_write(song, (5, 1, 0)), "dyad.gp5")
    starts = {note.start_beat for note in document.notes}
    assert starts == {4.0}
    assert sorted((note.string, note.fret) for note in document.notes) == [(2, 9), (3, 10)]
