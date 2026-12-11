"""Guitar Pro import: GP3/GP4/GP5 and GP7/GP8 conversion to Standard MIDI.

The tests build their own GP5 and GPIF fixtures so the suite has no binary
assets: PyGuitarPro can write GP5, and a GP7 file is a ZIP with
``Content/score.gpif`` inside.  Real files downloaded from the Musescore test
suite (``bend.gp5``, ``dead-note.gp``) were used for a manual smoke test; see
the task report.
"""
from __future__ import annotations

import io
import zipfile

import mido
import pytest

import guitarpro

from app.services.guitar_pro import (
    GuitarProParseError,
    GuitarProUnsupportedFormat,
    guitar_pro_to_midi,
    parse_guitar_pro_document,
)
from app.services.midi_parser import parse_midi


def _build_gp5(*, tempo: int = 120, notes=(), tuning=None, capo: int = 0) -> bytes:
    """Build a minimal one-measure GP5 file with the given note specs.

    ``notes`` is a list of ``(fret, string, type, bend_points)``; ``bend_points``
    is an optional list of ``(position, value)`` pairs. A fifth element is an
    optional dict with ``hammer`` (bool) and ``slides`` (list of
    ``guitarpro.SlideType``) for the technique tests. ``tuning`` overrides the
    open strings, highest string first; ``capo`` is the track's fret offset.
    """
    song = guitarpro.Song()
    song.tempo = tempo
    track = song.tracks[0]
    track.name = "Lead"
    track.offset = capo
    if tuning:
        track.strings = [
            guitarpro.GuitarString(index + 1, value)
            for index, value in enumerate(tuning)
        ]
    measure = track.measures[0]
    voice = measure.voices[0]

    for spec in notes:
        fret, string, note_type, bend_points = spec[:4]
        effects = spec[4] if len(spec) > 4 else {}
        beat = guitarpro.Beat(voice)
        beat.status = guitarpro.BeatStatus.normal
        beat.duration = guitarpro.Duration(guitarpro.Duration.quarter)
        voice.beats.append(beat)

        note = guitarpro.Note(beat, value=fret, string=string, type=note_type)
        note.velocity = 95
        if bend_points:
            note.effect.bend = guitarpro.BendEffect(
                type=guitarpro.BendType.bend,
                value=100,
                points=[
                    guitarpro.BendPoint(position=position, value=value)
                    for position, value in bend_points
                ],
            )
        note.effect.hammer = bool(effects.get("hammer", False))
        note.effect.slides = list(effects.get("slides", ()))
        if effects.get("vibrato"):
            note.effect.vibrato = True
        if effects.get("palm_mute"):
            note.effect.palmMute = True
        if effects.get("let_ring"):
            note.effect.letRing = True
        if effects.get("staccato"):
            note.effect.staccato = True
        if effects.get("accent"):
            note.effect.accentuatedNote = True
        if effects.get("heavy_accent"):
            note.effect.heavyAccentuatedNote = True
        if effects.get("ghost"):
            note.effect.ghostNote = True
        if effects.get("harmonic"):
            note.effect.harmonic = guitarpro.NaturalHarmonic()
        if effects.get("tremolo"):
            note.effect.tremoloPicking = guitarpro.TremoloPickingEffect(
                duration=guitarpro.Duration(guitarpro.Duration.sixteenth)
            )
        if effects.get("trill"):
            note.effect.trill = guitarpro.TrillEffect(
                fret=7, duration=guitarpro.Duration(guitarpro.Duration.sixteenth)
            )
        beat.notes.append(note)

    buffer = io.BytesIO()
    guitarpro.write(song, buffer, version=(5, 1, 0))
    return buffer.getvalue()


def _build_gpif_zip(*, tempo: int = 100, muted_second: bool = True) -> bytes:
    muted_property = (
        '<Property name="Muted"><Enable/></Property>' if muted_second else ""
    )
    xml = f"""<?xml version="1.0" encoding="utf-8"?>
<GPIF>
  <MasterTrack>
    <Automations>
      <Automation><Type>Tempo</Type><Bar>0</Bar><Position>0</Position><Value>{tempo} 2</Value></Automation>
    </Automations>
  </MasterTrack>
  <Tracks>
    <Track id="0">
      <Name>Lead</Name>
      <InstrumentSet><Type>electricGuitar</Type></InstrumentSet>
      <Staves>
        <Staff>
          <Properties>
            <Property name="Tuning"><Pitches>40 45 50 55 59 64</Pitches></Property>
          </Properties>
        </Staff>
      </Staves>
    </Track>
  </Tracks>
  <MasterBars>
    <MasterBar><Time>4/4</Time><Bars>0</Bars></MasterBar>
    <MasterBar><Time>4/4</Time><Bars>1</Bars></MasterBar>
  </MasterBars>
  <Bars>
    <Bar id="0"><Voices>0 -1 -1 -1</Voices></Bar>
    <Bar id="1"><Voices>1 -1 -1 -1</Voices></Bar>
  </Bars>
  <Voices>
    <Voice id="0"><Beats>0</Beats></Voice>
    <Voice id="1"><Beats>1</Beats></Voice>
  </Voices>
  <Beats>
    <Beat id="0"><Rhythm ref="0" /><Notes>0</Notes></Beat>
    <Beat id="1"><Rhythm ref="0" /><Notes>1</Notes></Beat>
  </Beats>
  <Notes>
    <Note id="0">
      <Properties>
        <Property name="Midi"><Number>67</Number></Property>
        <Property name="String"><String>5</String></Property>
        <Property name="Fret"><Fret>3</Fret></Property>
      </Properties>
    </Note>
    <Note id="1">
      <Properties>
        <Property name="Midi"><Number>64</Number></Property>
        <Property name="String"><String>4</String></Property>
        <Property name="Fret"><Fret>5</Fret></Property>
        {muted_property}
      </Properties>
    </Note>
  </Notes>
  <Rhythms><Rhythm id="0"><NoteValue>Quarter</NoteValue></Rhythm></Rhythms>
</GPIF>
"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Content/score.gpif", xml)
    return buffer.getvalue()


def _messages(midi_bytes: bytes):
    midi = mido.MidiFile(file=io.BytesIO(midi_bytes))
    return [
        message
        for track in midi.tracks
        for message in track
        if message.type != "end_of_track"
    ]


def test_gp5_import_preserves_dead_note_and_timing():
    data = _build_gp5(
        notes=[
            (3, 1, guitarpro.NoteType.normal, None),
            (5, 2, guitarpro.NoteType.dead, None),
        ]
    )
    midi_bytes = guitar_pro_to_midi(data, "chart.gp5")
    parsed = parse_midi(midi_bytes)

    assert parsed["bpm"] == pytest.approx(120.0)
    assert parsed["note_count"] == 2
    first, second = parsed["notes"]
    assert first["midi_note"] == 67
    assert first["velocity"] >= 2
    assert first["start_tick"] == 0
    assert second["midi_note"] == 64
    assert second["velocity"] == 1
    assert second["start_tick"] == 960


def test_gp5_import_writes_bend_with_rpn_and_pitch_wheel():
    data = _build_gp5(
        notes=[
            (1, 2, guitarpro.NoteType.normal, [(0, 0), (6, 4), (12, 4)]),
        ]
    )
    midi_bytes = guitar_pro_to_midi(data, "bend.gp5")
    messages = _messages(midi_bytes)

    rpn = [
        (message.control, message.value)
        for message in messages
        if message.type == "control_change" and message.control in (6, 100, 101)
    ]
    assert (101, 0) in rpn
    assert (100, 0) in rpn
    assert (6, 2) in rpn

    wheels = [message.pitch for message in messages if message.type == "pitchwheel"]
    assert 8191 in wheels


def test_gp5_bend_release_keeps_the_return_curve():
    """A bend played up and released carries both amounts and their timing."""
    data = _build_gp5(
        notes=[(1, 2, guitarpro.NoteType.normal, [(0, 0), (6, 4), (12, 0)])]
    )
    note = parse_guitar_pro_document(data, "bend.gp5").notes[0]
    # Quarter tones: 4 at position 6 (half the quarter note), back to 0 at 12.
    assert note.bend_semitones == pytest.approx(2.0)
    assert note.bend_reach_beats == pytest.approx(0.5)
    assert note.bend_release_semitones == pytest.approx(2.0)
    assert note.bend_release_beats == pytest.approx(1.0)


def test_gp5_bend_held_at_the_peak_has_no_release():
    held = _build_gp5(
        notes=[(1, 2, guitarpro.NoteType.normal, [(0, 0), (6, 4), (12, 4)])]
    )
    note = parse_guitar_pro_document(held, "held.gp5").notes[0]
    assert note.bend_semitones == pytest.approx(2.0)
    assert note.bend_release_semitones == pytest.approx(0.0)
    assert note.bend_release_beats == pytest.approx(0.0)

    pre_bend = _build_gp5(
        notes=[(1, 2, guitarpro.NoteType.normal, [(0, 4), (6, 4)])]
    )
    note = parse_guitar_pro_document(pre_bend, "prebend.gp5").notes[0]
    assert note.bend_semitones == pytest.approx(2.0)
    assert note.bend_reach_beats == pytest.approx(0.0)
    assert note.bend_release_semitones == pytest.approx(0.0)


def test_gp7_zip_import_reads_gpif_and_dead_note():
    midi_bytes = guitar_pro_to_midi(_build_gpif_zip(tempo=100), "chart.gp")
    parsed = parse_midi(midi_bytes)

    assert parsed["bpm"] == pytest.approx(100.0)
    assert parsed["note_count"] == 2
    first, second = parsed["notes"]
    assert first["midi_note"] == 67
    assert first["velocity"] >= 2
    assert second["midi_note"] == 64
    assert second["velocity"] == 1
    # The fixture's second note sits in the next 4/4 bar: four beats in.
    assert second["start_tick"] == 3840


def test_gp7_extension_is_treated_as_gpif_zip():
    midi_bytes = guitar_pro_to_midi(_build_gpif_zip(muted_second=False), "chart.gp7")
    parsed = parse_midi(midi_bytes)
    assert parsed["note_count"] == 2
    assert all(note["velocity"] >= 2 for note in parsed["notes"])


def test_generated_midi_contains_tempo_and_meter_meta_events():
    midi_bytes = guitar_pro_to_midi(_build_gpif_zip(tempo=144), "chart.gp")
    messages = _messages(midi_bytes)

    tempos = [message for message in messages if message.type == "set_tempo"]
    signatures = [message for message in messages if message.type == "time_signature"]
    assert tempos and tempos[0].tempo == mido.bpm2tempo(144)
    assert signatures
    assert signatures[0].numerator == 4
    assert signatures[0].denominator == 4


def test_gpx_is_rejected_with_export_instructions():
    with pytest.raises(GuitarProUnsupportedFormat) as error:
        guitar_pro_to_midi(b"BCFZ\x04\x10", "old.gpx")
    assert ".gp5" in str(error.value)
    assert ".gp" in str(error.value)


def test_unknown_extension_is_rejected():
    with pytest.raises(GuitarProUnsupportedFormat):
        guitar_pro_to_midi(b"", "chart.txt")


def test_corrupt_gp5_is_rejected():
    with pytest.raises(GuitarProParseError):
        guitar_pro_to_midi(b"not a guitar pro file", "chart.gp5")


def test_corrupt_gp_zip_is_rejected():
    with pytest.raises(GuitarProParseError):
        guitar_pro_to_midi(b"PK\x03\x04not really a zip", "chart.gp")


def test_gpif_without_notes_is_rejected():
    xml = (
        '<?xml version="1.0"?><GPIF><MasterBars><MasterBar><Time>4/4</Time>'
        '<Bars>0</Bars></MasterBar></MasterBars><Bars><Bar id="0">'
        "<Voices>0</Voices></Bar></Bars><Voices><Voice id=\"0\"><Beats>0"
        '</Beats></Voice></Voices><Beats><Beat id="0"><Rhythm ref="0" />'
        "<Notes></Notes></Beat></Beats><Rhythms><Rhythm id=\"0\"><NoteValue>"
        "Quarter</NoteValue></Rhythm></Rhythms></GPIF>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("Content/score.gpif", xml)

    with pytest.raises(GuitarProParseError):
        guitar_pro_to_midi(buffer.getvalue(), "empty.gp")
