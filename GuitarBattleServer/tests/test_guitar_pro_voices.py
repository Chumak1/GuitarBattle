"""GPIF structure: voices, staves, grace notes and the string order.

Guitar Pro 7/8 stores a lot of a bar in structures the first reader ignored:
a bar holds up to two voices, a track up to two staves, and an ornament is a
beat-level ``<GraceNotes>`` element rather than a property of the note.  Every
omission showed up in the editor as «ноты не распознались» (a note that lives
in the second voice) or «лишние ноты» (a tie destination whose origin sat in
the skipped voice became a second attack).

The string order is worth a note of its own: GPIF numbers the strings from the
**lowest** (0) to the highest, while the chart numbers them from the highest
(0).  ``<Pitches>[string] + <Fret> == <Midi>`` in every real file, and the chord
diagrams in the same file agree (``string="0"`` is the muted low E of an open
C), so the reader inverts the index.
"""
from __future__ import annotations

import io
import zipfile

import pytest

from app.services.guitar_pro import parse_guitar_pro_document


# ---------------------------------------------------------------------------
# Fixture builder
# ---------------------------------------------------------------------------
_TUNING_LOW_TO_HIGH = [40, 45, 50, 55, 59, 64]


def _note(
    index: int,
    *,
    string: int,
    fret: int,
    midi: int | None = None,
    grace: bool = False,
    tie: bool = False,
) -> str:
    """One ``<Note>``; ``string`` is the **file** string (0 = lowest)."""
    midi = _TUNING_LOW_TO_HIGH[string] + fret if midi is None else midi
    parts = [
        f'<Property name="String"><String>{string}</String></Property>',
        f'<Property name="Fret"><Fret>{fret}</Fret></Property>',
    ]
    if midi is not None:
        parts.insert(0, f'<Property name="Midi"><Number>{midi}</Number></Property>')
    properties = "".join(parts)
    tie_node = '<Tie destination="true" />' if tie else ""
    return (
        f'<Note id="{index}"><Properties>{properties}</Properties>'
        f"{tie_node}</Note>"
    )


def _beat(index: int, note_ids: list[int], *, rhythm: int = 0, grace: str = "") -> str:
    grace_node = f"<GraceNotes>{grace}</GraceNotes>" if grace else ""
    notes = " ".join(str(note) for note in note_ids)
    return (
        f'<Beat id="{index}">{grace_node}<Rhythm ref="{rhythm}" />'
        f"<Notes>{notes}</Notes></Beat>"
    )


def _voice(index: int, beat_ids: list[int]) -> str:
    return (
        f'<Voice id="{index}"><Beats>'
        f'{" ".join(str(beat) for beat in beat_ids)}</Beats></Voice>'
    )


def _bar(index: int, voice_ids: list[int]) -> str:
    refs = " ".join(str(voice) for voice in voice_ids)
    return f'<Bar id="{index}"><Voices>{refs} -1 -1</Voices></Bar>'


def _master_bar(bar_ids: list[int]) -> str:
    refs = " ".join(str(bar) for bar in bar_ids)
    return f"<MasterBar><Time>4/4</Time><Bars>{refs}</Bars></MasterBar>"


def _staff(tuning: str = "40 45 50 55 59 64") -> str:
    return (
        "<Staff><Properties>"
        f'<Property name="Tuning"><Pitches>{tuning}</Pitches></Property>'
        "</Properties></Staff>"
    )


def _score(
    *,
    notes: list[str],
    beats: list[str],
    voices: list[str],
    bars: list[str],
    master_bars: list[str],
    staves: list[str] | None = None,
) -> bytes:
    staves = staves or [_staff()]
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n<GPIF>'
        "<MasterTrack><Automations><Automation><Type>Tempo</Type>"
        "<Bar>0</Bar><Position>0</Position><Value>120 2</Value>"
        "</Automation></Automations></MasterTrack>"
        '<Tracks><Track id="0"><Name>Lead</Name>'
        "<InstrumentSet><Type>electricGuitar</Type></InstrumentSet>"
        f"<Staves>{''.join(staves)}</Staves></Track></Tracks>"
        f"<MasterBars>{''.join(master_bars)}</MasterBars>"
        f"<Bars>{''.join(bars)}</Bars>"
        f"<Voices>{''.join(voices)}</Voices>"
        f"<Beats>{''.join(beats)}</Beats>"
        f"<Notes>{''.join(notes)}</Notes>"
        "<Rhythms>"
        '<Rhythm id="0"><NoteValue>Quarter</NoteValue></Rhythm>'
        '<Rhythm id="1"><NoteValue>Half</NoteValue></Rhythm>'
        '<Rhythm id="2"><NoteValue>16th</NoteValue></Rhythm>'
        "</Rhythms>"
        "</GPIF>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Content/score.gpif", xml)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Voices
# ---------------------------------------------------------------------------
def test_both_voices_of_a_bar_are_imported_overlaid():
    """Voice 2 is a layer of the same bar, not a continuation of voice 1."""
    score = _score(
        notes=[
            _note(0, string=5, fret=0),
            _note(1, string=5, fret=2),
            _note(2, string=4, fret=3),
        ],
        beats=[
            _beat(0, [0]),
            _beat(1, [1]),
            _beat(2, [2], rhythm=1),  # half note on the same bar line
        ],
        voices=[_voice(0, [0, 1]), _voice(1, [2])],
        bars=[_bar(0, [0, 1])],
        master_bars=[_master_bar([0])],
    )

    document = parse_guitar_pro_document(score, "voices.gp")
    assert len(document.notes) == 3
    starts = sorted((round(note.start_beat, 3), note.string, note.fret) for note in document.notes)
    # The second voice starts at the bar line (0), not after voice 1's beats.
    assert starts == [(0.0, 0, 0), (0.0, 1, 3), (1.0, 0, 2)]
    assert document.notes[[n.string for n in document.notes].index(1)].duration_beats == 2.0


def test_tie_destination_in_the_first_voice_merges_with_a_second_voice_origin():
    """The origin lives in voice 2: the tie must merge, not add an attack."""
    score = _score(
        notes=[
            _note(0, string=5, fret=5),                      # origin, voice 2
            _note(1, string=5, fret=5, tie=True),            # destination, voice 1
        ],
        beats=[
            _beat(0, []),                 # voice 1: quarter rest on the bar line
            _beat(1, [1]),                # voice 1: the tie destination at beat 1
            _beat(2, [0]),                # voice 2: the origin at beat 0
        ],
        voices=[_voice(0, [0, 1]), _voice(1, [2])],
        bars=[_bar(0, [0, 1])],
        master_bars=[_master_bar([0])],
    )

    document = parse_guitar_pro_document(score, "tie-voice.gp")
    assert len(document.notes) == 1
    note = document.notes[0]
    assert note.start_beat == pytest.approx(0.0)
    assert note.duration_beats == pytest.approx(2.0)


# ---------------------------------------------------------------------------
# Staves
# ---------------------------------------------------------------------------
def test_two_staves_with_their_own_bars_are_both_imported():
    """A two-staff track (doubled guitar) keeps the notes of both staves."""
    score = _score(
        notes=[
            _note(0, string=5, fret=0),
            _note(1, string=4, fret=2),
        ],
        beats=[_beat(0, [0]), _beat(1, [1])],
        voices=[_voice(0, [0]), _voice(1, [1])],
        bars=[_bar(0, [0]), _bar(1, [1])],
        master_bars=[_master_bar([0, 1])],
        staves=[_staff(), _staff()],
    )

    document = parse_guitar_pro_document(score, "two-staves.gp")
    assert len(document.notes) == 2
    assert sorted((note.string, note.fret) for note in document.notes) == [(0, 0), (1, 2)]


def test_a_bar_shared_by_two_staves_is_read_once():
    """Both staves reference bar 0: the notes must not be doubled."""
    score = _score(
        notes=[_note(0, string=5, fret=3)],
        beats=[_beat(0, [0])],
        voices=[_voice(0, [0])],
        bars=[_bar(0, [0])],
        master_bars=[_master_bar([0, 0])],
        staves=[_staff(), _staff()],
    )

    document = parse_guitar_pro_document(score, "shared-bar.gp")
    assert len(document.notes) == 1
    assert document.notes[0].fret == 3


# ---------------------------------------------------------------------------
# Grace notes
# ---------------------------------------------------------------------------
def test_grace_beat_is_flagged_and_does_not_shift_the_beat():
    """A grace is an ornament: the following note keeps its beat position."""
    score = _score(
        notes=[
            _note(0, string=5, fret=3),
            _note(1, string=5, fret=5),
            _note(2, string=5, fret=7),
        ],
        beats=[
            _beat(0, [0]),                    # beat 0: plain quarter
            _beat(1, [1], rhythm=2, grace="BeforeBeat"),  # grace before beat 1
            _beat(2, [2]),                    # beat 1: main note (quarter)
        ],
        voices=[_voice(0, [0, 1, 2])],
        bars=[_bar(0, [0])],
        master_bars=[_master_bar([0])],
    )

    document = parse_guitar_pro_document(score, "grace.gp")
    starts = sorted(round(note.start_beat, 3) for note in document.notes)
    # 0, the grace just before beat 1, and beat 1 itself — the grace does not
    # push the main note to 1.25.
    assert starts == pytest.approx([0.0, 0.75, 1.0])
    grace_note = next(note for note in document.notes if note.fret == 5)
    assert "grace" in grace_note.effects
    main_note = next(note for note in document.notes if note.fret == 7)
    assert main_note.start_beat == pytest.approx(1.0)
    assert "grace" not in main_note.effects


def test_grace_beat_without_a_property_still_counts_as_one_attack():
    """The grace and its main note are two attacks, never one merged note."""
    score = _score(
        notes=[
            _note(0, string=5, fret=2),
            _note(1, string=5, fret=3),
        ],
        beats=[
            _beat(0, [0], rhythm=2, grace="OnBeat"),
            _beat(1, [1]),
        ],
        voices=[_voice(0, [0, 1])],
        bars=[_bar(0, [0])],
        master_bars=[_master_bar([0])],
    )

    document = parse_guitar_pro_document(score, "grace-on-beat.gp")
    assert len(document.notes) == 2
    assert sum(1 for note in document.notes if "grace" in note.effects) == 1


# ---------------------------------------------------------------------------
# String order
# ---------------------------------------------------------------------------
def test_string_index_is_inverted_and_pitch_falls_back_to_the_tuning():
    """``String`` 0 is the lowest string; a note without ``Midi`` still sounds."""
    score = _score(
        notes=[
            _note(0, string=0, fret=2, midi=None),   # low E, 2nd fret = F#2
            _note(1, string=5, fret=3, midi=None),   # high e, 3rd fret = G4
        ],
        beats=[_beat(0, [0]), _beat(1, [1])],
        voices=[_voice(0, [0, 1])],
        bars=[_bar(0, [0])],
        master_bars=[_master_bar([0])],
    )

    document = parse_guitar_pro_document(score, "strings.gp")
    low, high = sorted(document.notes, key=lambda note: note.start_beat)
    assert (low.string, low.fret, low.midi_note) == (5, 2, 42)
    assert (high.string, high.fret, high.midi_note) == (0, 3, 67)
    assert document.tuning == [64, 59, 55, 50, 45, 40]
