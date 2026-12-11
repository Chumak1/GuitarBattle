"""Song chart: validation, Guitar Pro import, MIDI seed and editor saves.

The chart (``ffchart``) is the source of truth for tabs, techniques and
scoring; the MIDI file stays the audio backing. These tests cover:

* schema validation the editor relies on (string 0..5, frets, techniques);
* GP5 import preserves string, fret, H/P, slide and dead note;
* GPIF (GP7/GP8) import preserves the same properties;
* a MIDI upload seeds a chart without losing a note;
* ``PUT /admin/songs/{id}/chart`` validates, re-renders the MIDI and bumps
  both revisions once;
* the public chart endpoint follows the song visibility rules and a song
  without a chart answers 404 (the client falls back to MIDI).
"""
from __future__ import annotations

import io
import uuid
import zipfile

import guitarpro
import mido
import pytest
from pydantic import ValidationError

from app.schemas.song_chart import ChartDocument
from app.services.guitar_pro import parse_guitar_pro_document
from app.services.midi_parser import parse_midi
from app.services.song_chart import chart_from_document, chart_from_midi
from tests import helpers
from tests.test_guitar_pro import _build_gp5

pytestmark = pytest.mark.db


def _admin_headers(admin_user):
    return admin_user["headers"]


def _chart_url(song_id: str) -> str:
    return f"{helpers.API}/admin/songs/{song_id}/chart"


def _technique_gp5() -> bytes:
    """One plain note, one hammer target, one slide, one dead note.

    The slide marker sits on the note the slide leaves (GP5 stores
    ``shiftSlideTo`` on the departure note); the next note of the same string
    is its destination.
    """
    return _build_gp5(
        notes=[
            (3, 1, guitarpro.NoteType.normal, None),
            (5, 1, guitarpro.NoteType.normal, None, {"hammer": True}),
            (
                5,
                1,
                guitarpro.NoteType.normal,
                None,
                {"slides": [guitarpro.SlideType.shiftSlideTo]},
            ),
            (7, 1, guitarpro.NoteType.normal, None),
            (3, 2, guitarpro.NoteType.dead, None),
        ]
    )


def _technique_gpif() -> bytes:
    """GPIF fixture with HopoDestination and a Slide flag on the pair."""
    xml = """<?xml version="1.0" encoding="utf-8"?>
<GPIF>
  <MasterTrack>
    <Automations>
      <Automation><Type>Tempo</Type><Bar>0</Bar><Position>0</Position><Value>120 2</Value></Automation>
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
  </MasterBars>
  <Bars>
    <Bar id="0"><Voices>0 -1 -1 -1</Voices></Bar>
  </Bars>
  <Voices>
    <Voice id="0"><Beats>0 1 2 3</Beats></Voice>
  </Voices>
  <Beats>
    <Beat id="0"><Rhythm ref="0" /><Notes>0</Notes></Beat>
    <Beat id="1"><Rhythm ref="0" /><Notes>1</Notes></Beat>
    <Beat id="2"><Rhythm ref="0" /><Notes>2</Notes></Beat>
    <Beat id="3"><Rhythm ref="0" /><Notes>3</Notes></Beat>
  </Beats>
  <Notes>
    <Note id="0">
      <Properties>
        <Property name="Midi"><Number>64</Number></Property>
        <Property name="String"><String>5</String></Property>
        <Property name="Fret"><Fret>0</Fret></Property>
      </Properties>
    </Note>
    <Note id="1">
      <Properties>
        <Property name="Midi"><Number>67</Number></Property>
        <Property name="String"><String>5</String></Property>
        <Property name="Fret"><Fret>3</Fret></Property>
        <Property name="HopoDestination"><Enable /></Property>
      </Properties>
    </Note>
    <Note id="2">
      <Properties>
        <Property name="Midi"><Number>69</Number></Property>
        <Property name="String"><String>5</String></Property>
        <Property name="Fret"><Fret>5</Fret></Property>
        <Property name="Slide"><Flags>1</Flags></Property>
      </Properties>
    </Note>
    <Note id="3">
      <Properties>
        <Property name="Midi"><Number>71</Number></Property>
        <Property name="String"><String>5</String></Property>
        <Property name="Fret"><Fret>7</Fret></Property>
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


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------
def test_chart_schema_normalises_techniques_and_anchors():
    chart = ChartDocument.model_validate(
        {
            "tempo": 140,
            "time_signature": [3, 4],
            "notes": [
                {"string": 0, "fret": 3, "start_beat": 0, "duration_beats": 0.5,
                 "technique": "hammer_on"},
                {"string": 0, "fret": 5, "start_beat": 0.5, "duration_beats": 0.5,
                 "technique": "slide", "slide_target_fret": 7},
                {"string": 1, "fret": 3, "start_beat": 1, "duration_beats": 0.5,
                 "technique": "dead"},
            ],
        }
    )
    assert chart.tempo_changes[0].beat == 0.0
    assert chart.time_signature_changes[0].numerator == 3
    assert [note.id for note in chart.notes] == ["n1", "n2", "n3"]
    assert chart.notes[1].slide_direction == "up"
    assert chart.notes[2].dead is True
    assert chart.notes[2].technique == "dead"


@pytest.mark.parametrize(
    "note",
    [
        {"string": 6, "fret": 3, "start_beat": 0, "duration_beats": 1},
        {"string": 0, "fret": 37, "start_beat": 0, "duration_beats": 1},
        {"string": 0, "fret": 3, "start_beat": -1, "duration_beats": 1},
        {"string": 0, "fret": 3, "start_beat": 0, "duration_beats": 0},
        {"string": 0, "fret": 3, "start_beat": 0, "duration_beats": 1,
         "technique": "tap"},
    ],
)
def test_chart_schema_rejects_invalid_notes(note):
    with pytest.raises(ValidationError):
        ChartDocument.model_validate({"notes": [note]})


def test_chart_schema_rejects_wrong_tuning_length():
    with pytest.raises(ValidationError):
        ChartDocument.model_validate({"tuning": [64, 59, 55], "notes": []})


# ---------------------------------------------------------------------------
# Guitar Pro import
# ---------------------------------------------------------------------------
def test_gp5_import_keeps_string_fret_and_techniques():
    document = parse_guitar_pro_document(_technique_gp5(), "techniques.gp5")
    chart = chart_from_document(document, source="guitar_pro")
    notes = chart["notes"]

    assert notes[0]["string"] == 0
    assert notes[0]["fret"] == 3
    assert notes[0]["technique"] == "none"

    # H/P lives on the target note only.
    assert notes[1]["fret"] == 5
    assert notes[1]["technique"] == "hammer_on"

    # The slide starts on fret 5 and names fret 7 as its destination.
    assert notes[2]["technique"] == "slide"
    assert notes[2]["slide_target_fret"] == 7
    assert notes[2]["slide_direction"] == "up"
    # ... and the destination keeps its own plain attack.
    assert notes[3]["fret"] == 7
    assert notes[3]["technique"] == "none"

    assert notes[4]["dead"] is True
    assert notes[4]["string"] == 1


def test_gpif_import_keeps_techniques_and_tuning():
    document = parse_guitar_pro_document(_technique_gpif(), "techniques.gp")
    chart = chart_from_document(document, source="guitar_pro")

    assert chart["tuning"] == [64, 59, 55, 50, 45, 40]
    notes = chart["notes"]
    assert [note["fret"] for note in notes] == [0, 3, 5, 7]
    assert [note["string"] for note in notes] == [0, 0, 0, 0]
    # HopoDestination marks the target of the legato pair.
    assert notes[1]["technique"] == "hammer_on"
    # The Slide flag (bit 0 = shift) marks the departure of the pair.
    assert notes[2]["technique"] == "slide"
    assert notes[2]["slide_target_fret"] == 7


def test_guitar_pro_midi_render_contains_dead_marker_and_slide_ramp():
    from app.services.song_chart import chart_to_midi

    chart = chart_from_document(
        parse_guitar_pro_document(_technique_gp5(), "techniques.gp5"),
        source="guitar_pro",
    )
    midi = mido.MidiFile(file=io.BytesIO(chart_to_midi(chart)))
    messages = [message for track in midi.tracks for message in track]

    velocities = [m.velocity for m in messages if m.type == "note_on"]
    assert 1 in velocities  # the dead note keeps the reserved marker
    wheels = [m.pitch for m in messages if m.type == "pitchwheel"]
    assert 8191 in wheels  # the slide ramp reaches its destination


# ---------------------------------------------------------------------------
# MIDI seed
# ---------------------------------------------------------------------------
def test_midi_seed_places_every_note_on_the_six_strings():
    midi = helpers.build_midi_bytes(note=64, duration_ticks=480)
    parsed = parse_midi(midi)
    chart = chart_from_midi(parsed, bpm=120, numerator=4, denominator=4)

    assert len(chart["notes"]) == parsed["note_count"] == 1
    note = chart["notes"][0]
    # E4 is the open high E: the lowest playable fret wins.
    assert note["string"] == 0
    assert note["fret"] == 0
    assert note["technique"] == "none"
    assert note["start_beat"] == 0.0
    assert note["duration_beats"] == pytest.approx(1.0)


def test_midi_seed_keeps_unplayable_pitches():
    # MIDI note 12 is far below the lowest string; the seed must not drop it.
    midi = helpers.build_midi_bytes(note=12)
    parsed = parse_midi(midi)
    chart = chart_from_midi(parsed, bpm=120)
    assert len(chart["notes"]) == 1
    assert 0 <= chart["notes"][0]["string"] <= 5
    assert 0 <= chart["notes"][0]["fret"] <= 36


def test_midi_seed_places_pitches_on_playable_strings():
    """A MIDI seed fingers each pitch like the client, not on the high string."""
    chart = chart_from_midi(parse_midi(helpers.build_midi_bytes(note=60)), bpm=120)
    note = chart["notes"][0]
    # C4 = the B string, fret 1 (the high e would need fret -4).
    assert (note["string"], note["fret"]) == (1, 1)

    high = chart_from_midi(parse_midi(helpers.build_midi_bytes(note=76)), bpm=120)
    assert (high["notes"][0]["string"], high["notes"][0]["fret"]) == (0, 12)

    low = chart_from_midi(parse_midi(helpers.build_midi_bytes(note=40)), bpm=120)
    assert (low["notes"][0]["string"], low["notes"][0]["fret"]) == (5, 0)


def test_midi_seed_spreads_a_high_melody_over_several_strings():
    """A phrase above the high E is not written as one long run on one row."""
    midi = io.BytesIO()
    track = mido.MidiTrack()
    midi_file = mido.MidiFile(type=1, ticks_per_beat=480)
    midi_file.tracks.append(track)
    track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(120)))
    for pitch in (70, 77, 70, 75, 70, 74, 70, 72, 70, 72, 77, 70):
        track.append(mido.Message("note_on", note=pitch, velocity=90, time=0))
        track.append(mido.Message("note_off", note=pitch, velocity=0, time=240))
    midi_file.save(file=midi)

    chart = chart_from_midi(parse_midi(midi.getvalue()), bpm=120)
    assert len(chart["notes"]) == 12
    strings = {note["string"] for note in chart["notes"]}
    assert len(strings) > 1
    # Every note keeps its sounding pitch on the chart tuning.
    tuning = chart["tuning"]
    assert [tuning[note["string"]] + note["fret"] for note in chart["notes"]] == [
        70, 77, 70, 75, 70, 74, 70, 72, 70, 72, 77, 70
    ]


def test_stored_single_string_midi_chart_is_repaired_on_read(
    db_client, db_session, admin_user
):
    """An old MIDI seed wrote every note on the high string; the editor heals it.

    The chart is rebuilt from its stored pitches the first time it is opened,
    stored once and returned unchanged afterwards (no revision churn).
    """
    from app.models.song import Song
    from app.services.song_chart import store_chart

    song = helpers.create_song(db_client, _admin_headers(admin_user))
    model = db_session.get(Song, uuid.UUID(song["id"]))
    # The shape a broken seed leaves: one string, frets 0..12 (pitches 64..76).
    broken = {
        "format": "ffchart",
        "source": "midi",
        "tuning": [64, 59, 55, 50, 45, 40],
        "tempo": 120,
        "time_signature": [4, 4],
        "notes": [
            {"string": 0, "fret": fret, "start_beat": beat, "duration_beats": 0.5}
            for beat, fret in enumerate((0, 2, 6, 8, 12, 4, 7))
        ],
    }
    store_chart(db_session, model, broken, source="midi")
    db_session.commit()

    first = db_client.get(_chart_url(song["id"]), headers=_admin_headers(admin_user))
    assert first.status_code == 200, first.text
    payload = first.json()
    notes = payload["chart"]["notes"]
    assert len(notes) == 7
    assert len({note["string"] for note in notes}) > 1
    tuning = payload["chart"]["tuning"]
    assert sorted(tuning[note["string"]] + note["fret"] for note in notes) == sorted(
        64 + fret for fret in (0, 2, 6, 8, 12, 4, 7)
    )

    again = db_client.get(_chart_url(song["id"]), headers=_admin_headers(admin_user))
    assert again.status_code == 200
    assert again.json()["revision"] == payload["revision"]
    assert again.json()["chart"]["notes"] == notes


# ---------------------------------------------------------------------------
# HTTP: admin chart endpoints
# ---------------------------------------------------------------------------
def test_gp_upload_creates_the_chart(db_client, db_session, admin_user):
    song = helpers.create_song(db_client, _admin_headers(admin_user))

    response = db_client.post(
        f"{helpers.API}/admin/songs/{song['id']}/files/midi",
        files={"file": ("chart.gp5", _technique_gp5(), "application/octet-stream")},
        headers=_admin_headers(admin_user),
    )
    assert response.status_code == 201, response.text

    chart_response = db_client.get(
        _chart_url(song["id"]), headers=_admin_headers(admin_user)
    )
    assert chart_response.status_code == 200, chart_response.text
    payload = chart_response.json()
    assert payload["revision"] == 1
    assert payload["source"] == "guitar_pro"
    assert payload["chart"]["format"] == "ffchart"
    techniques = [note["technique"] for note in payload["chart"]["notes"]]
    assert "hammer_on" in techniques
    assert "slide" in techniques
    assert "dead" in techniques


def test_midi_upload_seeds_a_chart(db_client, db_session, admin_user):
    song = helpers.create_song(db_client, _admin_headers(admin_user))

    response = db_client.post(
        f"{helpers.API}/admin/songs/{song['id']}/files/midi",
        files={"file": ("chart.mid", helpers.build_midi_bytes(note=67), "audio/midi")},
        headers=_admin_headers(admin_user),
    )
    assert response.status_code == 201, response.text

    chart = db_client.get(
        _chart_url(song["id"]), headers=_admin_headers(admin_user)
    ).json()
    assert chart["source"] == "midi"
    assert len(chart["chart"]["notes"]) == 1
    assert chart["chart"]["notes"][0]["fret"] == 3
    assert chart["chart"]["notes"][0]["string"] == 0


def test_put_chart_validates_stores_and_regenerates_midi(
    db_client, db_session, admin_user
):
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    upload = db_client.post(
        f"{helpers.API}/admin/songs/{song['id']}/files/midi",
        files={"file": ("chart.mid", helpers.build_midi_bytes(note=64), "audio/midi")},
        headers=_admin_headers(admin_user),
    )
    assert upload.status_code == 201, upload.text
    before = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}", headers=_admin_headers(admin_user)
    ).json()
    version_before = before["version"]

    payload = {
        "format": "ffchart",
        "tempo": 120,
        "time_signature": [4, 4],
        "tuning": [64, 59, 55, 50, 45, 40],
        "notes": [
            {"string": 0, "fret": 3, "start_beat": 0.0, "duration_beats": 1.0},
            {"string": 0, "fret": 5, "start_beat": 1.0, "duration_beats": 1.0,
             "technique": "hammer_on"},
            {"string": 1, "fret": 3, "start_beat": 2.0, "duration_beats": 1.0,
             "technique": "dead"},
        ],
    }
    saved = db_client.put(
        _chart_url(song["id"]), json=payload, headers=_admin_headers(admin_user)
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["revision"] == 2  # the upload created revision 1
    assert body["source"] == "manual"
    assert body["song_version"] == version_before + 1
    assert [note["technique"] for note in body["chart"]["notes"]] == [
        "none",
        "hammer_on",
        "dead",
    ]

    # The MIDI backing was regenerated: three attacks, the dead one at velocity 1.
    detail = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}", headers=_admin_headers(admin_user)
    ).json()
    midi_file = detail["assets"]["midi"]
    downloaded = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}/files/{midi_file['id']}/download",
        headers=_admin_headers(admin_user),
    )
    assert downloaded.status_code == 200
    parsed = parse_midi(downloaded.content)
    assert parsed["note_count"] == 3
    assert sorted(note["velocity"] for note in parsed["notes"])[0] == 1


def test_tied_note_round_trips_and_is_not_re_attacked(
    db_client, db_session, admin_user
):
    """``tied`` survives PUT/GET and the regenerated MIDI strikes once.

    Guitar Pro prints a tie as the same fret again with a tie arc; the chart
    keeps both heads and the flag says which one is a continuation. The MIDI
    backing still sounds a single attack held to the end of the chain, and the
    client leaves the tied head out of scoring.
    """
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    payload = {
        "format": "ffchart",
        "tempo": 120,
        "time_signature": [4, 4],
        "tuning": [64, 59, 55, 50, 45, 40],
        "notes": [
            {"string": 0, "fret": 3, "start_beat": 0.0, "duration_beats": 1.0},
            # Tie heads: written again at 1.0 and 2.0, held to 3.0.
            {"string": 0, "fret": 3, "start_beat": 1.0, "duration_beats": 1.0,
             "tied": True},
            {"string": 0, "fret": 3, "start_beat": 2.0, "duration_beats": 1.0,
             "tied": True},
            {"string": 1, "fret": 5, "start_beat": 3.0, "duration_beats": 1.0},
        ],
    }
    saved = db_client.put(
        _chart_url(song["id"]), json=payload, headers=_admin_headers(admin_user)
    )
    assert saved.status_code == 200, saved.text
    notes = saved.json()["chart"]["notes"]
    assert [note["tied"] for note in notes] == [False, True, True, False]
    assert [note["start_beat"] for note in notes] == [0.0, 1.0, 2.0, 3.0]
    assert [note["fret"] for note in notes[:3]] == [3, 3, 3]

    # A second read returns the stored flag as well (JSON, no migration).
    reread = db_client.get(_chart_url(song["id"]), headers=_admin_headers(admin_user))
    assert reread.status_code == 200
    assert [note["tied"] for note in reread.json()["chart"]["notes"]] == [
        False,
        True,
        True,
        False,
    ]

    # The MIDI has one note-on for the tie chain, held over all three heads.
    detail = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}", headers=_admin_headers(admin_user)
    ).json()
    midi_file = detail["assets"]["midi"]
    downloaded = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}/files/{midi_file['id']}/download",
        headers=_admin_headers(admin_user),
    )
    parsed = parse_midi(downloaded.content)
    assert parsed["note_count"] == 2  # the B5 attack and the tied G4 chain
    held = next(note for note in parsed["notes"] if note["midi_note"] == 67)
    assert held["start_tick"] == 0
    # One attack held to the end of the last tie head (3 beats).
    assert held["end_tick"] == 3 * int(parsed["ticks_per_beat"])


def test_bend_release_round_trips_and_renders_the_return(db_client, db_session, admin_user):
    """The two bend curves survive PUT/GET and the MIDI returns to the pitch."""
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    payload = {
        "format": "ffchart",
        "tempo": 120,
        "time_signature": [4, 4],
        "tuning": [64, 59, 55, 50, 45, 40],
        "notes": [
            {
                "string": 0,
                "fret": 7,
                "start_beat": 0.0,
                "duration_beats": 2.0,
                "bend_semitones": 2.0,
                "bend_reach_beats": 0.5,
                "bend_release_semitones": 2.0,
                "bend_release_beats": 1.5,
            },
            # A release without a bend is normalised away.
            {
                "string": 1,
                "fret": 5,
                "start_beat": 2.0,
                "duration_beats": 1.0,
                "bend_release_semitones": 2.0,
                "bend_release_beats": 0.5,
            },
        ],
    }
    saved = db_client.put(
        _chart_url(song["id"]), json=payload, headers=_admin_headers(admin_user)
    )
    assert saved.status_code == 200, saved.text
    notes = saved.json()["chart"]["notes"]
    assert notes[0]["bend_semitones"] == 2.0
    assert notes[0]["bend_reach_beats"] == 0.5
    assert notes[0]["bend_release_semitones"] == 2.0
    assert notes[0]["bend_release_beats"] == 1.5
    assert notes[1]["bend_release_semitones"] == 0.0
    assert notes[1]["bend_release_beats"] == 0.0

    detail = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}", headers=_admin_headers(admin_user)
    ).json()
    midi_file = detail["assets"]["midi"]
    downloaded = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}/files/{midi_file['id']}/download",
        headers=_admin_headers(admin_user),
    )
    midi = mido.MidiFile(file=io.BytesIO(downloaded.content))
    wheels = []
    tick = 0
    for message in midi.tracks[1]:
        tick += message.time
        if message.type == "pitchwheel":
            wheels.append((round(tick / midi.ticks_per_beat, 3), message.pitch))
    assert (0.5, 8191) in wheels  # the peak
    assert (1.5, 0) in wheels  # back to the written pitch


def test_put_chart_rejects_an_invalid_string(db_client, db_session, admin_user):
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    response = db_client.put(
        _chart_url(song["id"]),
        json={"notes": [{"string": 9, "fret": 3, "start_beat": 0, "duration_beats": 1}]},
        headers=_admin_headers(admin_user),
    )
    assert response.status_code == 422, response.text

def test_put_chart_unknown_song_is_404(db_client, db_session, admin_user):
    response = db_client.put(
        _chart_url("00000000-0000-0000-0000-000000000000"),
        json={"notes": []},
        headers=_admin_headers(admin_user),
    )
    assert response.status_code == 404, response.text


def test_seed_endpoint_needs_overwrite(db_client, db_session, admin_user):
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    db_client.post(
        f"{helpers.API}/admin/songs/{song['id']}/files/midi",
        files={"file": ("chart.mid", helpers.build_midi_bytes(note=64), "audio/midi")},
        headers=_admin_headers(admin_user),
    )

    first = db_client.post(
        f"{_chart_url(song['id'])}/seed", headers=_admin_headers(admin_user)
    )
    assert first.status_code == 409, first.text

    forced = db_client.post(
        f"{_chart_url(song['id'])}/seed?overwrite=true",
        headers=_admin_headers(admin_user),
    )
    assert forced.status_code == 200, forced.text
    assert forced.json()["chart"]["notes"][0]["fret"] == 0


def test_seed_endpoint_without_midi_is_404(db_client, db_session, admin_user):
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    response = db_client.post(
        f"{_chart_url(song['id'])}/seed", headers=_admin_headers(admin_user)
    )
    assert response.status_code == 404, response.text


# ---------------------------------------------------------------------------
# HTTP: public chart endpoint and visibility
# ---------------------------------------------------------------------------
def test_public_chart_is_served_with_the_detail(db_client, db_session, admin_user):
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    db_client.post(
        f"{helpers.API}/admin/songs/{song['id']}/files/midi",
        files={"file": ("chart.mid", helpers.build_midi_bytes(note=64), "audio/midi")},
        headers=_admin_headers(admin_user),
    )
    helpers.publish_song(db_client, _admin_headers(admin_user), song["id"])

    detail = db_client.get(f"{helpers.API}/songs/{song['slug']}").json()
    assert detail["chart_revision"] == 1
    assert detail["chart_url"].endswith(f"/songs/{song['slug']}/chart")

    chart = db_client.get(f"{helpers.API}/songs/{song['slug']}/chart")
    assert chart.status_code == 200, chart.text
    assert chart.json()["format"] == "ffchart"
    assert len(chart.json()["notes"]) == 1


def test_public_chart_repairs_a_single_string_midi_chart(
    db_client, db_session, admin_user
):
    """The client downloads the repaired chart, without opening the editor.

    The desktop client trusts a MIDI chart's strings unless every note sits on
    string 0; the player endpoint therefore heals an old seed on the first
    download and stores it once.
    """
    from app.models.song import Song
    from app.services.song_chart import store_chart

    song = helpers.create_song(db_client, _admin_headers(admin_user))
    model = db_session.get(Song, uuid.UUID(song["id"]))
    broken = {
        "format": "ffchart",
        "tuning": [64, 59, 55, 50, 45, 40],
        "tempo": 120,
        "time_signature": [4, 4],
        "notes": [
            {"string": 0, "fret": fret, "start_beat": beat, "duration_beats": 0.5}
            for beat, fret in enumerate((0, 2, 6, 8, 12, 4, 7))
        ],
    }
    store_chart(db_session, model, broken, source="midi")
    db_session.commit()
    helpers.publish_song(db_client, _admin_headers(admin_user), song["id"])

    first = db_client.get(f"{helpers.API}/songs/{song['slug']}/chart")
    assert first.status_code == 200, first.text
    payload = first.json()
    notes = payload["notes"]
    assert len(notes) == 7
    assert len({note["string"] for note in notes}) > 1
    tuning = payload["tuning"]
    assert sorted(tuning[note["string"]] + note["fret"] for note in notes) == sorted(
        64 + fret for fret in (0, 2, 6, 8, 12, 4, 7)
    )

    second = db_client.get(f"{helpers.API}/songs/{song['slug']}/chart")
    assert second.status_code == 200
    assert second.json() == payload
    # The repair was stored once: the chart revision did not move again.
    admin = db_client.get(
        _chart_url(song["id"]), headers=_admin_headers(admin_user)
    ).json()
    assert admin["revision"] == 2


def test_public_chart_leaves_a_guitar_pro_chart_alone(
    db_client, db_session, admin_user
):
    """Only ``source == "midi"`` charts are re-fingered."""
    from app.models.song import Song
    from app.services.song_chart import store_chart

    song = helpers.create_song(db_client, _admin_headers(admin_user))
    model = db_session.get(Song, uuid.UUID(song["id"]))
    chart = {
        "format": "ffchart",
        "tuning": [64, 59, 55, 50, 45, 40],
        "tempo": 120,
        "time_signature": [4, 4],
        # A written position on the high string is the file's own data.
        "notes": [
            {"string": 0, "fret": 3, "start_beat": 0, "duration_beats": 1},
            {"string": 0, "fret": 5, "start_beat": 1, "duration_beats": 1},
        ],
    }
    store_chart(db_session, model, chart, source="guitar_pro")
    db_session.commit()
    helpers.publish_song(db_client, _admin_headers(admin_user), song["id"])

    public = db_client.get(f"{helpers.API}/songs/{song['slug']}/chart").json()
    assert [note["string"] for note in public["notes"]] == [0, 0]
    admin = db_client.get(
        _chart_url(song["id"]), headers=_admin_headers(admin_user)
    ).json()
    assert [note["string"] for note in admin["chart"]["notes"]] == [0, 0]
    assert admin["revision"] == 1


def test_draft_chart_is_hidden_from_the_public_endpoint(
    db_client, db_session, admin_user
):
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    db_client.post(
        f"{helpers.API}/admin/songs/{song['id']}/files/midi",
        files={"file": ("chart.mid", helpers.build_midi_bytes(note=64), "audio/midi")},
        headers=_admin_headers(admin_user),
    )

    # Draft: 404 for anonymous and for a normal player, 200 for the admin.
    assert db_client.get(f"{helpers.API}/songs/{song['slug']}/chart").status_code == 404
    assert (
        db_client.get(
            f"{helpers.API}/songs/{song['slug']}/chart",
            headers=_admin_headers(admin_user),
        ).status_code
        == 200
    )
def test_song_without_chart_has_no_chart_url(db_client, db_session, admin_user):
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    helpers.publish_song(db_client, _admin_headers(admin_user), song["id"])

    detail = db_client.get(f"{helpers.API}/songs/{song['slug']}").json()
    assert detail["chart_url"] is None
    assert detail["chart_revision"] == 0
    assert db_client.get(f"{helpers.API}/songs/{song['slug']}/chart").status_code == 404


def test_admin_chart_without_a_chart_is_404(db_client, db_session, admin_user):
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    response = db_client.get(_chart_url(song["id"]), headers=_admin_headers(admin_user))
    assert response.status_code == 404
    assert "Chart" in response.json()["detail"]


def test_chart_requires_admin(db_client, db_session, user_account):
    response = db_client.get(
        _chart_url("00000000-0000-0000-0000-000000000000"),
        headers=user_account["headers"],
    )
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# Guitar Pro import from the editor
# ---------------------------------------------------------------------------
def _import_gp(client, headers, song_id, filename, data):
    return client.post(
        f"{helpers.API}/admin/songs/{song_id}/chart/import-guitar-pro",
        files={"file": (filename, data, "application/octet-stream")},
        headers=headers,
    )


def test_import_guitar_pro_creates_chart_and_midi(
    db_client, db_session, admin_user
):
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    version_before = song["version"]

    response = _import_gp(
        db_client,
        _admin_headers(admin_user),
        song["id"],
        "techniques.gp5",
        _technique_gp5(),
    )
    assert response.status_code == 200, response.text
    body = response.json()

    # One revision and exactly one song version per import.
    assert body["revision"] == 1
    assert body["source"] == "guitar_pro"
    assert body["song_version"] == version_before + 1

    notes = body["chart"]["notes"]
    assert [note["technique"] for note in notes] == [
        "none",
        "hammer_on",
        "slide",
        "none",
        "dead",
    ]
    assert notes[2]["slide_target_fret"] == 7
    assert notes[4]["dead"] is True

    # The active MIDI was regenerated from the same document.
    detail = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}",
        headers=_admin_headers(admin_user),
    ).json()
    assert detail["version"] == version_before + 1
    midi_file = detail["assets"]["midi"]
    assert midi_file is not None
    downloaded = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}/files/{midi_file['id']}/download",
        headers=_admin_headers(admin_user),
    )
    assert downloaded.status_code == 200
    parsed = parse_midi(downloaded.content)
    assert parsed["note_count"] == 5
    assert min(note["velocity"] for note in parsed["notes"]) == 1


def test_import_guitar_pro_replaces_an_existing_chart_once(
    db_client, db_session, admin_user
):
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    db_client.post(
        f"{helpers.API}/admin/songs/{song['id']}/files/midi",
        files={"file": ("chart.mid", helpers.build_midi_bytes(note=64), "audio/midi")},
        headers=_admin_headers(admin_user),
    )
    before = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}", headers=_admin_headers(admin_user)
    ).json()
    assert before["version"] == song["version"] + 1
    first_chart = db_client.get(
        _chart_url(song["id"]), headers=_admin_headers(admin_user)
    ).json()
    assert first_chart["revision"] == 1
    assert first_chart["source"] == "midi"

    replaced = _import_gp(
        db_client,
        _admin_headers(admin_user),
        song["id"],
        "techniques.gp5",
        _technique_gp5(),
    )
    assert replaced.status_code == 200, replaced.text
    body = replaced.json()
    assert body["revision"] == 2
    assert body["source"] == "guitar_pro"
    assert body["song_version"] == before["version"] + 1

    after = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}", headers=_admin_headers(admin_user)
    ).json()
    assert after["version"] == before["version"] + 1
    # Exactly two active files can never exist for the role.
    files = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}/files",
        headers=_admin_headers(admin_user),
    ).json()
    active_midi = [
        item for item in files if item["role"] == "midi" and item["is_active"]
    ]
    assert len(active_midi) == 1


def test_import_guitar_pro_accepts_a_gpif_file(db_client, db_session, admin_user):
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    response = _import_gp(
        db_client,
        _admin_headers(admin_user),
        song["id"],
        "techniques.gp",
        _technique_gpif(),
    )
    assert response.status_code == 200, response.text
    notes = response.json()["chart"]["notes"]
    assert [note["technique"] for note in notes] == [
        "none",
        "hammer_on",
        "slide",
        "none",
    ]


@pytest.mark.parametrize(
    ("filename", "data", "status"),
    [
        ("old.gpx", b"BCFZ\x04\x10\x01\x00", 415),
        ("chart.txt", b"hello", 415),
        ("broken.gp5", b"not a guitar pro file", 422),
        ("broken.gp", b"PK\x03\x04not really a zip", 422),
    ],
)
def test_import_guitar_pro_rejects_bad_files(
    db_client, db_session, admin_user, filename, data, status
):
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    response = _import_gp(
        db_client, _admin_headers(admin_user), song["id"], filename, data
    )
    assert response.status_code == status, response.text
    if status == 415:
        assert "Guitar Pro" in response.json()["detail"] or ".gp5" in response.json()["detail"]


def test_import_guitar_pro_rejects_oversized_file(
    db_client, db_session, admin_user, monkeypatch
):
    from app.config import settings

    song = helpers.create_song(db_client, _admin_headers(admin_user))
    monkeypatch.setattr(settings, "max_midi_upload_bytes", 1024, raising=False)
    response = _import_gp(
        db_client,
        _admin_headers(admin_user),
        song["id"],
        "big.gp5",
        b"x" * 2048,
    )
    assert response.status_code == 413, response.text


def test_import_guitar_pro_unknown_song_is_404(db_client, db_session, admin_user):
    response = _import_gp(
        db_client,
        _admin_headers(admin_user),
        "00000000-0000-0000-0000-000000000000",
        "chart.gp5",
        _technique_gp5(),
    )
    assert response.status_code == 404, response.text


def test_import_guitar_pro_requires_admin(db_client, db_session, user_account):
    response = _import_gp(
        db_client,
        user_account["headers"],
        "00000000-0000-0000-0000-000000000000",
        "chart.gp5",
        _technique_gp5(),
    )
    assert response.status_code == 403


def test_shifted_chart_round_trip_and_midi_offset(
    db_client, db_session, admin_user
):
    """Moving the chart to bar 4 stores beat 12 and renders tick 12*960.

    This is the editor's "start at a later bar" operation: the audio stays at
    beat 0 and the notes are shifted, so the game plays the audio intro before
    the first scoring target. No extra offset field exists or is needed.
    """
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    db_client.post(
        f"{helpers.API}/admin/songs/{song['id']}/files/midi",
        files={"file": ("chart.mid", helpers.build_midi_bytes(note=64), "audio/midi")},
        headers=_admin_headers(admin_user),
    )

    payload = {
        "format": "ffchart",
        "tempo": 120,
        "time_signature": [4, 4],
        "notes": [
            # Three empty 4/4 bars, then the first chart note on beat 12.
            {"string": 0, "fret": 3, "start_beat": 12.0, "duration_beats": 1.0},
            {"string": 0, "fret": 5, "start_beat": 13.0, "duration_beats": 0.5,
             "technique": "hammer_on"},
        ],
    }
    saved = db_client.put(
        _chart_url(song["id"]), json=payload, headers=_admin_headers(admin_user)
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert [note["start_beat"] for note in body["chart"]["notes"]] == [12.0, 13.0]

    # The public document keeps the shifted beats (the game reads them as is).
    helpers.publish_song(db_client, _admin_headers(admin_user), song["id"])
    public = db_client.get(f"{helpers.API}/songs/{song['slug']}/chart")
    assert public.status_code == 200, public.text
    assert [note["start_beat"] for note in public.json()["notes"]] == [12.0, 13.0]

    # The regenerated MIDI starts at tick 12*960 and keeps the 1-beat spacing.
    detail = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}", headers=_admin_headers(admin_user)
    ).json()
    midi_file = detail["assets"]["midi"]
    downloaded = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}/files/{midi_file['id']}/download",
        headers=_admin_headers(admin_user),
    )
    assert downloaded.status_code == 200
    parsed = parse_midi(downloaded.content)
    starts = sorted(note["start_tick"] for note in parsed["notes"])
    assert starts == [12 * 960, 13 * 960]


# ---------------------------------------------------------------------------
# Tuning of the imported Guitar Pro file
# ---------------------------------------------------------------------------
def _tuning_gpif(pitches: str, capo: int = 0) -> bytes:
    """GPIF fixture with the given low-first tuning and capo."""
    xml = f"""<?xml version="1.0" encoding="utf-8"?>
<GPIF>
  <MasterTrack>
    <Automations>
      <Automation><Type>Tempo</Type><Bar>0</Bar><Position>0</Position><Value>120 2</Value></Automation>
    </Automations>
  </MasterTrack>
  <Tracks>
    <Track id="0">
      <Name>Lead</Name>
      <InstrumentSet><Type>electricGuitar</Type></InstrumentSet>
      <Staves>
        <Staff>
          <Properties>
            <Property name="Tuning"><Pitches>{pitches}</Pitches></Property>
            <Property name="CapoFret"><Fret>{capo}</Fret></Property>
          </Properties>
        </Staff>
      </Staves>
    </Track>
  </Tracks>
  <MasterBars><MasterBar><Time>4/4</Time><Bars>0</Bars></MasterBar></MasterBars>
  <Bars><Bar id="0"><Voices>0 -1 -1 -1</Voices></Bar></Bars>
  <Voices><Voice id="0"><Beats>0</Beats></Voice></Voices>
  <Beats><Beat id="0"><Rhythm ref="0" /><Notes>0</Notes></Beat></Beats>
  <Notes>
    <Note id="0">
      <Properties>
        <Property name="Midi"><Number>40</Number></Property>
        <Property name="String"><String>5</String></Property>
        <Property name="Fret"><Fret>0</Fret></Property>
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


def test_gp5_import_keeps_drop_d_and_dadgad_tunings():
    document = parse_guitar_pro_document(
        _build_gp5(
            notes=[(0, 6, guitarpro.NoteType.normal, None)],
            tuning=[64, 59, 55, 50, 45, 38],
        ),
        "drop-d.gp5",
    )
    chart = chart_from_document(document, source="guitar_pro")
    # High E first, exactly as written in Guitar Pro.
    assert chart["tuning"] == [64, 59, 55, 50, 45, 38]
    assert chart["capo"] == 0
    # The written low-E string is the Drop D string: open D, not open E.
    assert chart["notes"][0]["string"] == 5
    assert chart["notes"][0]["fret"] == 0

    dadgad = chart_from_document(
        parse_guitar_pro_document(
            _build_gp5(
                notes=[(0, 1, guitarpro.NoteType.normal, None)],
                tuning=[62, 57, 55, 50, 45, 38],
            ),
            "dadgad.gp5",
        ),
        source="guitar_pro",
    )
    assert dadgad["tuning"] == [62, 57, 55, 50, 45, 38]


def test_gp5_import_keeps_capo():
    chart = chart_from_document(
        parse_guitar_pro_document(
            _build_gp5(
                notes=[(2, 3, guitarpro.NoteType.normal, None)],
                tuning=[64, 59, 55, 50, 45, 40],
                capo=2,
            ),
            "capo.gp5",
        ),
        source="guitar_pro",
    )
    assert chart["capo"] == 2
    assert chart["tuning"] == [64, 59, 55, 50, 45, 40]


def test_gpif_import_keeps_tuning_and_capo():
    chart = chart_from_document(
        parse_guitar_pro_document(_tuning_gpif("38 45 50 55 57 62"), "dadgad.gp"),
        source="guitar_pro",
    )
    assert chart["tuning"] == [62, 57, 55, 50, 45, 38]

    capo = chart_from_document(
        parse_guitar_pro_document(
            _tuning_gpif("38 45 50 55 59 64", capo=3), "capo.gp"
        ),
        source="guitar_pro",
    )
    assert capo["tuning"] == [64, 59, 55, 50, 45, 38]
    assert capo["capo"] == 3


def test_seven_string_tuning_falls_back_to_standard():
    chart = chart_from_document(
        parse_guitar_pro_document(
            _build_gp5(
                notes=[(0, 1, guitarpro.NoteType.normal, None)],
                tuning=[64, 59, 55, 50, 45, 38, 33],
            ),
            "seven.gp5",
        ),
        source="guitar_pro",
    )
    assert chart["tuning"] == [64, 59, 55, 50, 45, 40]


def test_saving_a_chart_preserves_its_tuning(db_client, db_session, admin_user):
    """An editor save must not silently standardise a Drop D chart."""
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    payload = {
        "format": "ffchart",
        "tempo": 120,
        "time_signature": [4, 4],
        "tuning": [64, 59, 55, 50, 45, 38],
        "notes": [
            {"string": 5, "fret": 0, "start_beat": 0, "duration_beats": 1},
        ],
    }
    saved = db_client.put(
        _chart_url(song["id"]), json=payload, headers=_admin_headers(admin_user)
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["chart"]["tuning"] == [64, 59, 55, 50, 45, 38]

    detail = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}", headers=_admin_headers(admin_user)
    ).json()
    midi_file = detail["assets"]["midi"]
    downloaded = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}/files/{midi_file['id']}/download",
        headers=_admin_headers(admin_user),
    )
    parsed = parse_midi(downloaded.content)
    # Open low string in Drop D is D2 (38), not E2 (40).
    assert parsed["notes"][0]["midi_note"] == 38


def test_chart_total_beats_keeps_the_outro_and_extends_the_midi(
    db_client, db_session, admin_user
):
    """123 bars of notes + 7 bars of instrumental outro = 130 bars.

    The chart carries ``total_beats``; the regenerated MIDI ends there, so the
    outro is not cut off by the last note.
    """
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    payload = {
        "format": "ffchart",
        "tempo": 120,
        "time_signature": [4, 4],
        "total_beats": 130 * 4,
        "notes": [
            # Last note ends at bar 123 (beat 492), not at the song end.
            {"string": 0, "fret": 3, "start_beat": 488, "duration_beats": 4},
        ],
    }
    saved = db_client.put(
        _chart_url(song["id"]), json=payload, headers=_admin_headers(admin_user)
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["chart"]["total_beats"] == 520

    detail = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}", headers=_admin_headers(admin_user)
    ).json()
    midi_file = detail["assets"]["midi"]
    downloaded = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}/files/{midi_file['id']}/download",
        headers=_admin_headers(admin_user),
    )
    assert downloaded.status_code == 200
    midi = mido.MidiFile(file=io.BytesIO(downloaded.content))
    # 520 beats at 960 ticks/beat; the end-of-track sits after the outro, not
    # at the last note (492 beats).
    last_tick = 0
    for track in midi.tracks:
        last_tick = max(last_tick, sum(message.time for message in track))
    assert last_tick == 520 * 960


def test_chart_total_beats_is_never_shorter_than_the_last_note():
    chart = ChartDocument.model_validate(
        {
            "total_beats": 5,
            "notes": [
                {"string": 0, "fret": 3, "start_beat": 10, "duration_beats": 2},
            ],
        }
    )
    assert chart.total_beats == 12


def test_gp5_combined_effects_stay_one_note():
    """Vibrato/palm mute/etc. are effects on one note, never extra attacks."""
    data = _build_gp5(
        notes=[
            (
                3,
                1,
                guitarpro.NoteType.normal,
                None,
                {
                    "vibrato": True,
                    "palm_mute": True,
                    "let_ring": True,
                    "staccato": True,
                    "accent": True,
                    "heavy_accent": True,
                    "ghost": True,
                    "harmonic": True,
                    "tremolo": True,
                    "trill": True,
                },
            )
        ]
    )
    chart = chart_from_document(
        parse_guitar_pro_document(data, "effects.gp5"), source="guitar_pro"
    )
    assert len(chart["notes"]) == 1
    assert set(chart["notes"][0]["effects"]) == {
        "vibrato",
        "palm_mute",
        "let_ring",
        "staccato",
        "accent",
        "heavy_accent",
        "ghost",
        "harmonic_natural",
        "tremolo",
        "trill",
    }


def test_gp5_tie_keeps_both_heads_and_sets_the_flag():
    """A tie head is a written note (same fret, next beat) with ``tied``."""
    data = _build_gp5(
        notes=[
            (3, 1, guitarpro.NoteType.normal, None),
            (3, 1, guitarpro.NoteType.tie, None),
        ]
    )
    chart = chart_from_document(
        parse_guitar_pro_document(data, "tie.gp5"), source="guitar_pro"
    )
    assert len(chart["notes"]) == 2
    assert [note["tied"] for note in chart["notes"]] == [False, True]
    assert [note["start_beat"] for note in chart["notes"]] == [0.0, 1.0]
    assert [note["duration_beats"] for note in chart["notes"]] == [1.0, 1.0]


def test_effects_round_trip_through_the_chart_api(db_client, admin_user):
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    payload = {
        "format": "ffchart",
        "tempo": 120,
        "time_signature": [4, 4],
        "notes": [
            {
                "string": 0,
                "fret": 3,
                "start_beat": 0,
                "duration_beats": 2,
                "effects": ["vibrato", "palm_mute"],
            }
        ],
    }
    saved = db_client.put(
        _chart_url(song["id"]), json=payload, headers=_admin_headers(admin_user)
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["chart"]["notes"][0]["effects"] == ["vibrato", "palm_mute"]

    bad = db_client.put(
        _chart_url(song["id"]),
        json={**payload, "notes": [{**payload["notes"][0], "effects": ["nope"]}]},
        headers=_admin_headers(admin_user),
    )
    assert bad.status_code == 422


def test_effect_flag_round_trip_in_the_editor_payload(db_client, admin_user):
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    payload = {
        "format": "ffchart",
        "notes": [
            {
                "string": 0,
                "fret": 3,
                "start_beat": 0,
                "duration_beats": 1,
                "effects": ["vibrato"],
                "technique": "hammer_on",
            }
        ],
    }
    saved = db_client.put(
        _chart_url(song["id"]), json=payload, headers=_admin_headers(admin_user)
    )
    assert saved.json()["chart"]["notes"][0]["technique"] == "hammer_on"
    assert saved.json()["chart"]["notes"][0]["effects"] == ["vibrato"]


def test_gpif_combined_effects_and_tapping():
    xml = """<?xml version="1.0" encoding="utf-8"?>
<GPIF>
  <MasterTrack><Automations>
    <Automation><Type>Tempo</Type><Bar>0</Bar><Position>0</Position><Value>120 2</Value></Automation>
  </Automations></MasterTrack>
  <Tracks><Track id="0"><Name>Lead</Name>
    <InstrumentSet><Type>electricGuitar</Type></InstrumentSet>
    <Staves><Staff><Properties>
      <Property name="Tuning"><Pitches>40 45 50 55 59 64</Pitches></Property>
    </Properties></Staff></Staves>
  </Track></Tracks>
  <MasterBars><MasterBar><Time>4/4</Time><Bars>0</Bars></MasterBar></MasterBars>
  <Bars><Bar id="0"><Voices>0 -1 -1 -1</Voices></Bar></Bars>
  <Voices><Voice id="0"><Beats>0</Beats></Voice></Voices>
  <Beats><Beat id="0"><Rhythm ref="0"/><Notes>0</Notes></Beat></Beats>
  <Notes><Note id="0"><Properties>
    <Property name="Midi"><Number>64</Number></Property>
    <Property name="String"><String>5</String></Property>
    <Property name="Fret"><Fret>0</Fret></Property>
    <Property name="Vibrato"><Enable /></Property>
    <Property name="PalmMute"><Enable /></Property>
    <Property name="LetRing"><Enable /></Property>
    <Property name="Staccato"><Enable /></Property>
    <Property name="Accentuated"><Enable /></Property>
    <Property name="HeavyAccentuated"><Enable /></Property>
    <Property name="Ghost"><Enable /></Property>
    <Property name="Tapping"><Enable /></Property>
    <Property name="Harmonic"><Enable /><Type>Pinch</Type></Property>
    <Property name="Trill"><Enable /></Property>
    <Property name="TremoloPicking"><Enable /></Property>
  </Properties></Note></Notes>
  <Rhythms><Rhythm id="0"><NoteValue>Quarter</NoteValue></Rhythm></Rhythms>
</GPIF>
"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("Content/score.gpif", xml)
    chart = chart_from_document(
        parse_guitar_pro_document(buffer.getvalue(), "fx.gp"), source="guitar_pro"
    )
    assert len(chart["notes"]) == 1
    assert set(chart["notes"][0]["effects"]) == {
        "vibrato",
        "palm_mute",
        "let_ring",
        "staccato",
        "accent",
        "heavy_accent",
        "ghost",
        "tapping",
        "harmonic_pinch",
        "trill",
        "tremolo",
    }


def test_audio_volumes_round_trip_and_clamp(db_client, admin_user):
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    payload = {
        "format": "ffchart",
        "notes": [],
        "audio_volumes": {
            "drums": 0.2,
            "guitar": 0.8,
            "instrumental": 2.0,   # clamped to 1.0
            "bass": -1.0,          # clamped to 0.0
        },
    }
    saved = db_client.put(
        _chart_url(song["id"]), json=payload, headers=_admin_headers(admin_user)
    )
    assert saved.status_code == 200, saved.text
    volumes = saved.json()["chart"]["audio_volumes"]
    assert volumes == {"drums": 0.2, "guitar": 0.8, "instrumental": 1.0, "bass": 0.0}

    reloaded = db_client.get(
        _chart_url(song["id"]), headers=_admin_headers(admin_user)
    ).json()["chart"]["audio_volumes"]
    assert reloaded == volumes

    bad = db_client.put(
        _chart_url(song["id"]),
        json={**payload, "audio_volumes": {"piano": 0.5}},
        headers=_admin_headers(admin_user),
    )
    assert bad.status_code == 422


def test_old_chart_has_empty_audio_volumes(db_client, admin_user):
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    saved = db_client.put(
        _chart_url(song["id"]),
        json={"format": "ffchart", "notes": []},
        headers=_admin_headers(admin_user),
    )
    assert saved.status_code == 200
    # Missing map = defaults on both sides, never an error.
    assert saved.json()["chart"]["audio_volumes"] == {}


def test_audio_offsets_round_trip_and_clamp(db_client, admin_user):
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    payload = {
        "format": "ffchart",
        "notes": [],
        "audio_offsets": {
            "instrumental": 4.0,
            "drums": 70.0,   # clamped to 64
            "bass": -70.0,   # clamped to -64
            "guitar": -4.0,  # negative = audio starts before beat 0
        },
    }
    saved = db_client.put(
        _chart_url(song["id"]), json=payload, headers=_admin_headers(admin_user)
    )
    assert saved.status_code == 200, saved.text
    offsets = saved.json()["chart"]["audio_offsets"]
    assert offsets == {"instrumental": 4.0, "drums": 64.0, "bass": -64.0, "guitar": -4.0}

    reloaded = db_client.get(
        _chart_url(song["id"]), headers=_admin_headers(admin_user)
    ).json()["chart"]["audio_offsets"]
    assert reloaded == offsets

    bad = db_client.put(
        _chart_url(song["id"]),
        json={**payload, "audio_offsets": {"piano": 1.0}},
        headers=_admin_headers(admin_user),
    )
    assert bad.status_code == 422


def test_old_chart_has_empty_audio_offsets(db_client, admin_user):
    song = helpers.create_song(db_client, _admin_headers(admin_user))
    saved = db_client.put(
        _chart_url(song["id"]),
        json={"format": "ffchart", "notes": []},
        headers=_admin_headers(admin_user),
    )
    assert saved.status_code == 200
    assert saved.json()["chart"]["audio_offsets"] == {}
