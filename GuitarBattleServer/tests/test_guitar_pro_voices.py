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
    properties: str = "",
) -> str:
    """One ``<Note>``; ``string`` is the **file** string (0 = lowest)."""
    midi = _TUNING_LOW_TO_HIGH[string] + fret if midi is None else midi
    parts = [
        f'<Property name="String"><String>{string}</String></Property>',
        f'<Property name="Fret"><Fret>{fret}</Fret></Property>',
    ]
    if midi is not None:
        parts.insert(0, f'<Property name="Midi"><Number>{midi}</Number></Property>')
    properties = "".join(parts) + properties
    tie_node = '<Tie destination="true" />' if tie else ""
    return (
        f'<Note id="{index}"><Properties>{properties}</Properties>'
        f"{tie_node}</Note>"
    )


def _slide(flags: int) -> str:
    """GPIF ``Slide`` property as Guitar Pro writes it (no ``<Enable/>``)."""
    return f'<Property name="Slide"><Flags>{flags}</Flags></Property>'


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


def _rhythm(
    identifier: int,
    value: str,
    *,
    dots: int = 0,
    tuplet: tuple[int, int] | None = None,
) -> str:
    """One ``<Rhythm>``; ``dots``/``tuplet`` are the GPIF notation extras."""
    parts = [f'<Rhythm id="{identifier}"><NoteValue>{value}</NoteValue>']
    if dots:
        parts.append(f'<AugmentationDot count="{dots}" />')
    if tuplet is not None:
        numerator, denominator = tuplet
        parts.append(f'<PrimaryTuplet num="{numerator}" den="{denominator}" />')
    parts.append("</Rhythm>")
    return "".join(parts)


_DEFAULT_RHYTHMS = [
    _rhythm(0, "Quarter"),
    _rhythm(1, "Half"),
    _rhythm(2, "16th"),
    _rhythm(3, "Whole"),
]


def _score(
    *,
    notes: list[str],
    beats: list[str],
    voices: list[str],
    bars: list[str],
    master_bars: list[str],
    staves: list[str] | None = None,
    rhythms: list[str] | None = None,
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
        f"<Rhythms>{''.join(rhythms or _DEFAULT_RHYTHMS)}</Rhythms>"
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


def test_a_tie_never_merges_across_voices(db_client=None):
    """Voices are independent layers: a tie only continues its own voice.

    GP keeps the two voices of a bar separate, so a ``tie`` destination in
    voice 1 must never stretch a voice-2 note of the same string and pitch —
    that used to swallow the other voice's attack and leave a hole in the riff.
    """
    score = _score(
        notes=[
            _note(0, string=5, fret=5),            # voice 2: its own attack
            _note(1, string=5, fret=5, tie=True),  # voice 1: a tie with no origin
        ],
        beats=[
            _beat(0, []),                 # voice 1: quarter rest on the bar line
            _beat(1, [1]),                # voice 1: the tie destination at beat 1
            _beat(2, [0]),                # voice 2: an unrelated attack at beat 0
        ],
        voices=[_voice(0, [0, 1]), _voice(1, [2])],
        bars=[_bar(0, [0, 1])],
        master_bars=[_master_bar([0])],
    )

    document = parse_guitar_pro_document(score, "tie-voice.gp")
    # Both notes survive: the voice-2 attack keeps its duration and the
    # orphaned tie destination becomes a normal attack of voice 1.
    assert len(document.notes) == 2
    by_voice = sorted(
        (note.start_beat, note.duration_beats) for note in document.notes
    )
    assert by_voice == [(0.0, 1.0), (1.0, 1.0)]
    assert all(not note.raw_tie for note in document.notes)


def test_tie_across_the_bar_line_merges_within_the_voice():
    """The common case: a note held over the bar line, same voice."""
    score = _score(
        notes=[
            _note(0, string=5, fret=3),
            _note(1, string=5, fret=3, tie=True),
        ],
        beats=[_beat(0, [0], rhythm=3), _beat(1, [1], rhythm=3)],
        voices=[_voice(0, [0]), _voice(1, [1])],
        bars=[_bar(0, [0]), _bar(1, [1])],
        master_bars=[_master_bar([0]), _master_bar([1])],
        staves=[_staff(), _staff()],
    )

    document = parse_guitar_pro_document(score, "tie-barline.gp")
    assert len(document.notes) == 1
    assert document.notes[0].start_beat == pytest.approx(0.0)
    assert document.notes[0].duration_beats == pytest.approx(8.0)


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


# ---------------------------------------------------------------------------
# The reported "Mystery 666" bar: 16th dyads, a tied bass note, dotted and
# triplet rhythms, an empty beat slot and a slide out of a held note.
# ---------------------------------------------------------------------------
_RHYTHMS = [
    _rhythm(0, "Quarter"),
    _rhythm(1, "Half"),
    _rhythm(2, "16th"),
    _rhythm(3, "Whole"),
    _rhythm(4, "16th", dots=1),              # dotted 16th = 0.375
    _rhythm(5, "16th", tuplet=(3, 2)),       # 16th triplet  = 1/6
]


def test_bar_two_of_the_report_is_reproduced_note_for_note():
    """Bar 2 = beats 4-8: G9/G8 upper dyads over a tied D10, then G0.

    The riff is written as 16th notes in two voices. The upper voice attacks
    every sixteenth (G9, G8, G0, G9...), the lower voice strikes D10 on the bar
    line and holds it with ties. Simultaneous notes must stay simultaneous and
    the tie must give one long D10 instead of a second attack.
    """
    score = _score(
        notes=[
            _note(0, string=3, fret=9),   # G9  (file string 3 = the G string)
            _note(1, string=3, fret=8),   # G8
            _note(2, string=3, fret=0),   # G0
            _note(3, string=3, fret=9),   # G9
            _note(4, string=0, fret=10),  # D10 (the dropped low string)
            _note(5, string=0, fret=10, tie=True),
            _note(6, string=0, fret=10, tie=True),
            _note(7, string=0, fret=10, tie=True),
        ],
        beats=[
            # Bars 0-1 are the empty intro (bar 1 has no notes at all).
            _beat(0, []),
            # Bar 2: upper voice, four 16ths.
            _beat(1, [0], rhythm=2),
            _beat(2, [1], rhythm=2),
            _beat(3, [2], rhythm=2),
            _beat(4, [3], rhythm=2),
            # Bar 2: lower voice, D10 struck once and held with ties.
            _beat(5, [4], rhythm=2),
            _beat(6, [5], rhythm=2),
            _beat(7, [6], rhythm=2),
            _beat(8, [7], rhythm=2),
        ],
        voices=[_voice(0, [0]), _voice(1, [1, 2, 3, 4]), _voice(2, [5, 6, 7, 8])],
        bars=[_bar(0, [0]), _bar(1, [1, 2])],
        master_bars=[_master_bar([0]), _master_bar([1])],
        rhythms=_RHYTHMS,
    )

    document = parse_guitar_pro_document(score, "bar2.gp")
    rows = sorted(
        (round(note.start_beat, 3), note.string, note.fret,
         round(note.duration_beats, 3))
        for note in document.notes
    )
    assert rows == [
        (4.0, 2, 9, 0.25),    # G9  ┐ dyad on the bar line
        (4.0, 5, 10, 1.0),    # D10 ┘ held through the tied sixteenths
        (4.25, 2, 8, 0.25),   # G8
        (4.5, 2, 0, 0.25),    # G0
        (4.75, 2, 9, 0.25),   # G9
    ]


def test_dotted_and_triplet_rhythms_keep_their_time():
    """A dotted 16th is 0.375 and a 16th triplet is 1/6, not 0.25."""
    score = _score(
        notes=[
            _note(0, string=5, fret=5),
            _note(1, string=5, fret=7),
        ],
        beats=[_beat(0, [0], rhythm=4), _beat(1, [1], rhythm=5)],
        voices=[_voice(0, [0, 1])],
        bars=[_bar(0, [0])],
        master_bars=[_master_bar([0])],
        rhythms=_RHYTHMS,
    )

    document = parse_guitar_pro_document(score, "rhythms.gp")
    first, second = sorted(document.notes, key=lambda note: note.start_beat)
    assert first.start_beat == pytest.approx(0.0)
    assert first.duration_beats == pytest.approx(0.375)
    assert second.start_beat == pytest.approx(0.375)
    assert second.duration_beats == pytest.approx(1 / 6)


def test_placeholder_beat_slot_advances_the_voice():
    """A ``-1`` slot keeps one entry per beat: the next note must not shift left."""
    score = _score(
        notes=[
            _note(0, string=5, fret=5),
            _note(1, string=5, fret=7),
        ],
        beats=[_beat(0, [0]), _beat(1, [1])],
        voices=[_voice(0, [0, -1, 1])],
        bars=[_bar(0, [0])],
        master_bars=[_master_bar([0])],
        rhythms=_RHYTHMS,
    )

    document = parse_guitar_pro_document(score, "gap.gp")
    starts = sorted(note.start_beat for note in document.notes)
    # The placeholder re-uses the previous quarter note: beat 1 for the second
    # note instead of 0 (which would put it on top of the first one).
    assert starts == pytest.approx([0.0, 2.0])


def test_slide_out_of_a_held_note_targets_the_next_note():
    """``(7)/9``: a slide whose source is a long held note.

    The source is whole-note long, so the destination starts *inside* its
    duration; the slide must still connect the two note heads on one string.
    """
    score = _score(
        notes=[
            _note(0, string=2, fret=7, properties=_slide(1)),
            _note(1, string=2, fret=9),
        ],
        beats=[_beat(0, [0], rhythm=1), _beat(1, [1], rhythm=1)],
        voices=[_voice(0, [0, 1])],
        bars=[_bar(0, [0])],
        master_bars=[_master_bar([0])],
        rhythms=_RHYTHMS,
    )

    document = parse_guitar_pro_document(score, "slide-held.gp")
    source, target = sorted(document.notes, key=lambda note: note.start_beat)
    assert source.technique == "slide"
    assert source.slide_target_fret == 9
    assert source.slide_direction == "up"
    assert source.slide_semitones == pytest.approx(2.0)
    assert target.technique == "none"


def test_held_note_does_not_stop_a_slide_into_the_next_note():
    """An ``into*`` marker on a note that starts inside a tied source."""
    score = _score(
        notes=[
            _note(0, string=2, fret=7),                 # held source
            _note(1, string=2, fret=9, properties=_slide(16)),
        ],
        beats=[_beat(0, [0], rhythm=1), _beat(1, [1], rhythm=1)],
        voices=[_voice(0, [0, 1])],
        bars=[_bar(0, [0])],
        master_bars=[_master_bar([0])],
        rhythms=_RHYTHMS,
    )

    document = parse_guitar_pro_document(score, "slide-into-held.gp")
    source, target = sorted(document.notes, key=lambda note: note.start_beat)
    assert source.technique == "slide"
    assert source.slide_target_fret == 9
    assert target.technique == "none"

