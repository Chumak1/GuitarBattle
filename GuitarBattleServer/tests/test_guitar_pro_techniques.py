"""Guitar Pro import regressions: slide ownership and tie merging.

Two defects seen on a re-imported ``.gp`` chart:

* a slide *into* a note (``intofrombelow``/``intofromabove``) was rewritten as
  a slide *out* of that note to the following note of the string, which drew a
  diagonal line to a note Guitar Pro never mentioned;
* a tie destination was looked up in the last eight notes and matched on
  string+pitch alone, so it either vanished (origin further back) or stretched
  an unrelated earlier attack and swallowed the note after it.

The fixtures are generated in-test: a GP7 file is a ZIP with
``Content/score.gpif`` inside, and PyGuitarPro writes the GP5 files.
"""
from __future__ import annotations

import io
import zipfile

import guitarpro
import pytest

from app.services.guitar_pro import GuitarProDocument, parse_guitar_pro_document
from tests.test_guitar_pro import _build_gp5

#: Open strings as GPIF lists them: lowest string first.
_TUNING_LOW_TO_HIGH = [40, 45, 50, 55, 59, 64]


# ---------------------------------------------------------------------------
# GPIF fixture builder
# ---------------------------------------------------------------------------
def _note(
    string: int,
    fret: int,
    *,
    midi: int | None = None,
    properties: str = "",
    tie: bool = False,
) -> dict:
    """One GPIF note; ``string`` is the **chart** string (0 = highest).

    Guitar Pro numbers the strings the other way round in ``score.gpif`` — 0 is
    the lowest string — so the fixture inverts it, exactly like the reader.
    """
    file_string = 5 - string
    return {
        "midi": _TUNING_LOW_TO_HIGH[file_string] + fret if midi is None else midi,
        "string": file_string,
        "fret": fret,
        "properties": properties,
        "tie": tie,
    }


def _slide(flags: int, *, enable: str = "") -> str:
    """GPIF ``Slide`` property in the form Guitar Pro 7/8 writes it.

    Real files carry ``<Flags>`` and no ``<Enable/>`` node; ``enable`` adds one
    for the disabled variants the format also allows.
    """
    return f'<Property name="Slide">{enable}<Flags>{flags}</Flags></Property>'


def _build_gpif(
    bars: list[list[tuple[int, list[int]]]],
    notes: list[dict],
    *,
    rhythms: dict[int, str] | None = None,
    tempo: int = 120,
) -> bytes:
    """Build a GP7 ZIP.

    ``bars`` is a list of master bars; each holds ``(rhythm_id, note_ids)``
    beats in order.  A beat advances the bar cursor by its rhythm value, so a
    bar that does not fill its meter simply leaves the rest empty.
    """
    rhythms = rhythms or {0: "Quarter", 1: "Whole", 2: "16th"}

    note_nodes = []
    for index, note in enumerate(notes):
        tie = '<Tie destination="true" />' if note["tie"] else ""
        note_nodes.append(
            f'<Note id="{index}">'
            "<Properties>"
            f'<Property name="Midi"><Number>{note["midi"]}</Number></Property>'
            f'<Property name="String"><String>{note["string"]}</String></Property>'
            f'<Property name="Fret"><Fret>{note["fret"]}</Fret></Property>'
            f'{note["properties"]}'
            "</Properties>"
            f"{tie}"
            "</Note>"
        )

    beat_nodes: list[str] = []
    voice_nodes: list[str] = []
    bar_nodes: list[str] = []
    master_nodes: list[str] = []
    beat_index = 0
    for bar_index, beats in enumerate(bars):
        beat_ids = []
        for rhythm_id, note_ids in beats:
            beat_ids.append(str(beat_index))
            beat_nodes.append(
                f'<Beat id="{beat_index}"><Rhythm ref="{rhythm_id}" />'
                f'<Notes>{" ".join(str(item) for item in note_ids)}</Notes></Beat>'
            )
            beat_index += 1
        voice_nodes.append(
            f'<Voice id="{bar_index}"><Beats>{" ".join(beat_ids)}</Beats></Voice>'
        )
        bar_nodes.append(
            f'<Bar id="{bar_index}"><Voices>{bar_index} -1 -1 -1</Voices></Bar>'
        )
        master_nodes.append(
            f"<MasterBar><Time>4/4</Time><Bars>{bar_index}</Bars></MasterBar>"
        )

    rhythm_nodes = "".join(
        f'<Rhythm id="{identifier}"><NoteValue>{value}</NoteValue></Rhythm>'
        for identifier, value in rhythms.items()
    )

    xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n<GPIF>'
        "<MasterTrack><Automations><Automation><Type>Tempo</Type>"
        f"<Bar>0</Bar><Position>0</Position><Value>{tempo} 2</Value>"
        "</Automation></Automations></MasterTrack>"
        "<Tracks><Track id=\"0\"><Name>Lead</Name>"
        "<InstrumentSet><Type>electricGuitar</Type></InstrumentSet>"
        "<Staves><Staff><Properties>"
        f'<Property name="Tuning"><Pitches>'
        f'{" ".join(str(pitch) for pitch in _TUNING_LOW_TO_HIGH)}</Pitches></Property>'
        "</Properties></Staff></Staves></Track></Tracks>"
        f"<MasterBars>{''.join(master_nodes)}</MasterBars>"
        f"<Bars>{''.join(bar_nodes)}</Bars>"
        f"<Voices>{''.join(voice_nodes)}</Voices>"
        f"<Beats>{''.join(beat_nodes)}</Beats>"
        f"<Notes>{''.join(note_nodes)}</Notes>"
        f"<Rhythms>{rhythm_nodes}</Rhythms>"
        "</GPIF>"
    )

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Content/score.gpif", xml)
    return buffer.getvalue()


def _parse_gpif(data: bytes) -> GuitarProDocument:
    return parse_guitar_pro_document(data, "chart.gp")


def _strings_notes(document: GuitarProDocument, string: int = 0):
    return [
        note
        for note in document.notes
        if note.string == string and not note.muted
    ]


# ---------------------------------------------------------------------------
# Slides
# ---------------------------------------------------------------------------
def test_incoming_slide_moves_to_the_previous_note():
    """``intofrombelow`` on a note: the line starts on the previous note."""
    data = _build_gpif(
        bars=[[(0, [0]), (0, [1]), (0, [2])]],
        notes=[
            _note(0, 5),
            _note(0, 7, properties=_slide(16)),
            _note(0, 9),
        ],
    )

    notes = _strings_notes(_parse_gpif(data))
    assert [note.technique for note in notes] == ["slide", "none", "none"]
    # The gesture is drawn from fret 5 to fret 7: exactly the two note heads
    # Guitar Pro connects.
    assert notes[0].slide_target_fret == 7
    assert notes[0].slide_direction == "up"
    assert notes[0].slide_semitones == pytest.approx(2.0)
    # The note carrying the marker keeps its own plain attack.
    assert notes[1].slide_target_fret is None
    # ... and the slide is never retargeted to the note *after* it.
    assert notes[2].slide_target_fret is None


def test_incoming_slide_from_above_points_down():
    data = _build_gpif(
        bars=[[(0, [0]), (0, [1])]],
        notes=[_note(0, 9), _note(0, 7, properties=_slide(32))],
    )

    notes = _strings_notes(_parse_gpif(data))
    assert notes[0].technique == "slide"
    assert notes[0].slide_direction == "down"
    assert notes[0].slide_semitones == pytest.approx(-2.0)
    assert notes[1].technique == "none"


def test_outgoing_slide_targets_the_next_note():
    data = _build_gpif(
        bars=[[(0, [0]), (0, [1]), (0, [2])]],
        notes=[
            _note(0, 5, properties=_slide(8)),
            _note(0, 7),
            _note(0, 9),
        ],
    )

    notes = _strings_notes(_parse_gpif(data))
    assert notes[0].technique == "slide"
    assert notes[0].slide_target_fret == 7
    assert notes[0].slide_direction == "up"
    assert notes[1].technique == "none"
    assert notes[2].technique == "none"


def test_outgoing_slide_downwards_uses_the_marker_direction():
    data = _build_gpif(
        bars=[[(0, [0]), (0, [1])]],
        notes=[_note(0, 7, properties=_slide(4)), _note(0, 5)],
    )

    notes = _strings_notes(_parse_gpif(data))
    assert notes[0].technique == "slide"
    assert notes[0].slide_direction == "down"
    assert notes[0].slide_target_fret == 5


def test_shift_slide_without_direction_reads_the_destination_fret():
    """Bit 1 is a shift slide: no direction, the next fret decides it."""
    data = _build_gpif(
        bars=[[(0, [0]), (0, [1])]],
        notes=[_note(0, 7, properties=_slide(1)), _note(0, 5)],
    )

    notes = _strings_notes(_parse_gpif(data))
    assert notes[0].technique == "slide"
    assert notes[0].slide_direction == "down"
    assert notes[0].slide_target_fret == 5


def test_outgoing_slide_without_a_reachable_destination_stays_open_ended():
    """A note three beats after the slide ends is not its destination."""
    data = _build_gpif(
        bars=[[(0, [0])], [(0, [1])]],
        notes=[_note(0, 5, properties=_slide(8)), _note(0, 9)],
    )

    notes = _strings_notes(_parse_gpif(data))
    assert notes[0].technique == "slide"
    assert notes[0].slide_target_fret is None
    assert notes[0].slide_direction == "up"
    assert notes[1].technique == "none"


@pytest.mark.parametrize(
    "properties",
    [
        pytest.param(
            '<Property name="Slide"><Enable>false</Enable>'
            "<Flags>8</Flags></Property>",
            id="enable-false",
        ),
        pytest.param(_slide(0), id="no-flags"),
        pytest.param('<Property name="Slide"><Enable /></Property>', id="no-value"),
    ],
)
def test_disabled_slide_property_yields_no_slide(properties):
    """A leftover ``Slide`` node is not a gesture."""
    data = _build_gpif(
        bars=[[(0, [0]), (0, [1])]],
        notes=[_note(0, 5, properties=properties), _note(0, 7)],
    )

    notes = _strings_notes(_parse_gpif(data))
    assert [note.technique for note in notes] == ["none", "none"]


def test_slide_property_with_an_enable_node_still_works():
    """Some exporters add ``<Enable/>``; the flags stay authoritative."""
    data = _build_gpif(
        bars=[[(0, [0]), (0, [1])]],
        notes=[
            _note(0, 5, properties=_slide(8, enable="<Enable />")),
            _note(0, 7),
        ],
    )

    notes = _strings_notes(_parse_gpif(data))
    assert notes[0].technique == "slide"
    assert notes[0].slide_target_fret == 7


def test_slide_never_replaces_a_hammer_on_target():
    """One note has one technique: the legato pair wins over a slide marker."""
    data = _build_gpif(
        bars=[[(0, [0]), (0, [1]), (0, [2])]],
        notes=[
            _note(0, 5),
            _note(
                0,
                7,
                properties='<Property name="HopoDestination"><Enable /></Property>',
            ),
            _note(0, 9, properties=_slide(16)),
        ],
    )

    notes = _strings_notes(_parse_gpif(data))
    assert notes[1].technique == "hammer_on"
    assert notes[2].technique == "none"
    assert notes[2].slide_target_fret is None


# ---------------------------------------------------------------------------
# Bends
# ---------------------------------------------------------------------------
def test_gpif_bend_release_is_imported():
    """``origin = peak``, ``destination = 0``: the note starts bent and comes back."""
    properties = (
        '<Property name="Bended"><Enable /></Property>'
        '<Property name="BendOriginValue"><Float>100</Float></Property>'
        '<Property name="BendDestinationValue"><Float>0</Float></Property>'
        '<Property name="BendDestinationOffset"><Float>100</Float></Property>'
    )
    data = _build_gpif(
        bars=[[(0, [0])]],
        notes=[_note(0, 5, properties=properties)],
    )

    note = _strings_notes(_parse_gpif(data))[0]
    # 100 GPIF units = 2 semitones; the release completes at the note end.
    assert note.bend_semitones == pytest.approx(2.0)
    assert note.bend_reach_beats == pytest.approx(0.0)
    assert note.bend_release_semitones == pytest.approx(2.0)
    assert note.bend_release_beats == pytest.approx(1.0)


def test_gpif_bend_up_has_no_release():
    properties = (
        '<Property name="Bended"><Enable /></Property>'
        '<Property name="BendOriginValue"><Float>0</Float></Property>'
        '<Property name="BendDestinationValue"><Float>100</Float></Property>'
        '<Property name="BendDestinationOffset"><Float>50</Float></Property>'
    )
    data = _build_gpif(
        bars=[[(0, [0])]],
        notes=[_note(0, 5, properties=properties)],
    )

    note = _strings_notes(_parse_gpif(data))[0]
    assert note.bend_semitones == pytest.approx(2.0)
    assert note.bend_reach_beats == pytest.approx(0.5)
    assert note.bend_release_semitones == pytest.approx(0.0)
    assert note.bend_release_beats == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Ties
# ---------------------------------------------------------------------------
def test_tie_head_is_kept_as_a_note_with_the_flag():
    """Guitar Pro prints the same fret again: the chart keeps both heads."""
    data = _build_gpif(
        bars=[[(0, [0]), (0, [1])]],
        notes=[_note(0, 0), _note(0, 0, tie=True)],
    )

    notes = _strings_notes(_parse_gpif(data))
    assert len(notes) == 2
    assert [note.tied for note in notes] == [False, True]
    assert [note.start_beat for note in notes] == pytest.approx([0.0, 1.0])
    # Neither head is stretched: every note keeps its written duration.
    assert [note.duration_beats for note in notes] == pytest.approx([1.0, 1.0])
    assert [note.fret for note in notes] == [0, 0]


def test_tie_heads_keep_their_written_position_and_duration():
    """A chain of heads is written out exactly as the file has it."""
    data = _build_gpif(
        bars=[[(0, [0]), (0, [1]), (0, [2]), (0, [3])]],
        notes=[
            _note(0, 5),
            _note(0, 5, tie=True),
            _note(0, 5, tie=True),
            _note(0, 5, tie=True),
        ],
    )

    notes = _strings_notes(_parse_gpif(data))
    assert len(notes) == 4
    assert [note.tied for note in notes] == [False, True, True, True]
    assert [round(note.start_beat, 3) for note in notes] == [0.0, 1.0, 2.0, 3.0]
    assert all(note.duration_beats == pytest.approx(1.0) for note in notes)


def test_tie_head_without_an_origin_is_kept_and_flagged():
    """GP stores ties whose origin sits in a voice that is not imported."""
    data = _build_gpif(
        bars=[[(0, [0])]],
        notes=[_note(0, 3, tie=True)],
    )

    notes = _strings_notes(_parse_gpif(data))
    assert len(notes) == 1
    assert notes[0].start_beat == pytest.approx(0.0)
    assert notes[0].tied is True


def test_tie_does_not_hide_the_chord_between_origin_and_head():
    """A chord between the attack and the tie head is untouched."""
    origin = _note(5, 0)  # low E, whole bar
    bar0_decoys = [_note(string, string) for string in range(5)]
    bar1_decoys = [_note(string, string + 2) for string in range(5)]
    destination = _note(5, 0, tie=True)

    data = _build_gpif(
        bars=[
            [(1, [0, 1, 2, 3, 4, 5])],  # whole note + five-string chord
            [(0, [6, 7, 8, 9, 10, 11])],  # next bar, the tie head
        ],
        notes=[origin, *bar0_decoys, *bar1_decoys, destination],
    )

    document = _parse_gpif(data)
    assert len(document.notes) == 12
    low_e = [
        note for note in document.notes if note.string == 5 and note.midi_note == 40
    ]
    assert len(low_e) == 2
    assert [note.tied for note in low_e] == [False, True]
    assert low_e[0].duration_beats == pytest.approx(4.0)  # not stretched


# ---------------------------------------------------------------------------
# GP5 ties (PyGuitarPro path)
# ---------------------------------------------------------------------------
def test_gp5_tie_head_keeps_the_flag():
    data = _build_gp5(
        notes=[
            (5, 1, guitarpro.NoteType.normal, None),
            (5, 1, guitarpro.NoteType.tie, None),
        ]
    )

    document = parse_guitar_pro_document(data, "tie.gp5")
    assert len(document.notes) == 2
    assert [note.tied for note in document.notes] == [False, True]
    assert [note.duration_beats for note in document.notes] == pytest.approx([1.0, 1.0])


def test_gp5_tie_head_without_an_origin_is_kept():
    data = _build_gp5(notes=[(5, 1, guitarpro.NoteType.tie, None)])

    document = parse_guitar_pro_document(data, "orphan-tie.gp5")
    assert len(document.notes) == 1
    assert document.notes[0].start_beat == pytest.approx(0.0)
    assert document.notes[0].tied is True
    # The file's second string (B, open 59) with fret 5.
    assert document.notes[0].midi_note == 64
