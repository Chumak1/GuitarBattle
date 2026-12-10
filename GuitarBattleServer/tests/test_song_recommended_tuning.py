"""Per-song recommended tuning: hint written by the admin or the GP importer.

The field is only player-facing: it never changes playback or scoring, and the
game still fits the chart to the player's own tuning and string count.
"""
from __future__ import annotations

import io
import zipfile

import guitarpro
import pytest

from tests import helpers
from tests.test_guitar_pro import _build_gp5

pytestmark = pytest.mark.db

API = "/api/v1"


def _gp5(tuning, *, capo: int = 0) -> bytes:
    return _build_gp5(
        notes=[(0, 6, guitarpro.NoteType.normal, None)],
        tuning=tuning,
        capo=capo,
    )


def _gpif(pitches: str) -> bytes:
    xml = f"""<?xml version="1.0" encoding="utf-8"?>
<GPIF>
  <MasterTrack><Automations>
    <Automation><Type>Tempo</Type><Bar>0</Bar><Position>0</Position><Value>120 2</Value></Automation>
  </Automations></MasterTrack>
  <Tracks><Track id="0"><Name>Lead</Name>
    <InstrumentSet><Type>electricGuitar</Type></InstrumentSet>
    <Staves><Staff><Properties>
      <Property name="Tuning"><Pitches>{pitches}</Pitches></Property>
    </Properties></Staff></Staves>
  </Track></Tracks>
  <MasterBars><MasterBar><Time>4/4</Time><Bars>0</Bars></MasterBar></MasterBars>
  <Bars><Bar id="0"><Voices>0 -1 -1 -1</Voices></Bar></Bars>
  <Voices><Voice id="0"><Beats>0</Beats></Voice></Voices>
  <Beats><Beat id="0"><Rhythm ref="0"/><Notes>0</Notes></Beat></Beats>
  <Notes><Note id="0"><Properties>
    <Property name="Midi"><Number>40</Number></Property>
    <Property name="String"><String>5</String></Property>
    <Property name="Fret"><Fret>0</Fret></Property>
  </Properties></Note></Notes>
  <Rhythms><Rhythm id="0"><NoteValue>Quarter</NoteValue></Rhythm></Rhythms>
</GPIF>
"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("Content/score.gpif", xml)
    return buffer.getvalue()


def _import_gp(client, headers, song_id, filename, data):
    return client.post(
        f"{API}/admin/songs/{song_id}/chart/import-guitar-pro",
        files={"file": (filename, data, "application/octet-stream")},
        headers=headers,
    )


def _detail(client, headers, song_id):
    return client.get(f"{API}/admin/songs/{song_id}", headers=headers).json()


def test_create_list_and_detail_include_the_hint(db_client, admin_user):
    song = helpers.create_song(
        db_client, admin_user["headers"], recommended_tuning="Drop D"
    )
    assert song["recommended_tuning"] == "Drop D"

    listed = db_client.get(
        f"{API}/admin/songs", headers=admin_user["headers"]
    ).json()["items"]
    row = next(item for item in listed if item["id"] == song["id"])
    assert row["recommended_tuning"] == "Drop D"

    detail = _detail(db_client, admin_user["headers"], song["id"])
    assert detail["recommended_tuning"] == "Drop D"


def test_omitted_field_is_null_and_update_sets_and_clears(db_client, admin_user):
    song = helpers.create_song(db_client, admin_user["headers"])
    assert song["recommended_tuning"] is None

    updated = db_client.patch(
        f"{API}/admin/songs/{song['id']}",
        json={"recommended_tuning": "  DADGAD  "},
        headers=admin_user["headers"],
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["recommended_tuning"] == "DADGAD"

    cleared = db_client.patch(
        f"{API}/admin/songs/{song['id']}",
        json={"recommended_tuning": None},
        headers=admin_user["headers"],
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["recommended_tuning"] is None


def test_too_long_hint_is_rejected(db_client, admin_user):
    song = helpers.create_song(db_client, admin_user["headers"])
    response = db_client.patch(
        f"{API}/admin/songs/{song['id']}",
        json={"recommended_tuning": "x" * 65},
        headers=admin_user["headers"],
    )
    assert response.status_code == 422


def test_public_summary_and_detail_expose_the_hint(
    db_client, admin_user, user_account
):
    song = helpers.create_song(
        db_client, admin_user["headers"], recommended_tuning="Open G"
    )
    helpers.publish_song(db_client, admin_user["headers"], song["id"])

    summary = db_client.get(f"{API}/songs").json()["items"][0]
    assert summary["recommended_tuning"] == "Open G"

    detail = db_client.get(f"{API}/songs/{song['slug']}").json()
    assert detail["recommended_tuning"] == "Open G"


def test_gp_import_fills_the_hint_only_when_empty(db_client, admin_user):
    drop_d = helpers.create_song(db_client, admin_user["headers"])
    response = _import_gp(
        db_client,
        admin_user["headers"],
        drop_d["id"],
        "drop-d.gp5",
        _gp5([64, 59, 55, 50, 45, 38]),
    )
    assert response.status_code == 200, response.text
    assert _detail(db_client, admin_user["headers"], drop_d["id"])[
        "recommended_tuning"
    ] == "Drop D"

    dadgad = helpers.create_song(db_client, admin_user["headers"])
    _import_gp(
        db_client,
        admin_user["headers"],
        dadgad["id"],
        "dadgad.gp5",
        _gp5([62, 57, 55, 50, 45, 38]),
    )
    assert _detail(db_client, admin_user["headers"], dadgad["id"])[
        "recommended_tuning"
    ] == "DADGAD"

    # A known GPIF tuning gets the same short label.
    gpif = helpers.create_song(db_client, admin_user["headers"])
    _import_gp(
        db_client,
        admin_user["headers"],
        gpif["id"],
        "drop-d.gp",
        _gpif("38 45 50 55 59 64"),
    )
    assert _detail(db_client, admin_user["headers"], gpif["id"])[
        "recommended_tuning"
    ] == "Drop D"


def test_unknown_tuning_uses_note_names(db_client, admin_user):
    song = helpers.create_song(db_client, admin_user["headers"])
    _import_gp(
        db_client,
        admin_user["headers"],
        song["id"],
        "weird.gp5",
        _gp5([64, 59, 55, 50, 45, 37]),
    )
    # High string first, exactly like the chart order.
    assert _detail(db_client, admin_user["headers"], song["id"])[
        "recommended_tuning"
    ] == "E B G D A C#"


def test_manual_hint_is_never_overwritten_by_import(db_client, admin_user):
    song = helpers.create_song(
        db_client, admin_user["headers"], recommended_tuning="My own tuning"
    )
    response = _import_gp(
        db_client,
        admin_user["headers"],
        song["id"],
        "drop-d.gp5",
        _gp5([64, 59, 55, 50, 45, 38]),
    )
    assert response.status_code == 200, response.text
    assert _detail(db_client, admin_user["headers"], song["id"])[
        "recommended_tuning"
    ] == "My own tuning"
