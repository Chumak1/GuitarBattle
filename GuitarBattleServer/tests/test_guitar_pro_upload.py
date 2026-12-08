"""Admin upload of Guitar Pro files through the existing MIDI endpoint.

The endpoint still stores ``role=midi``; a Guitar Pro upload is converted to a
Standard MIDI file first.  These tests exercise the HTTP contract the admin
panel uses, including version bumping and clear 415/422 errors.
"""
from __future__ import annotations

import guitarpro
import pytest

from app.services.midi_parser import parse_midi
from tests import helpers
from tests.test_guitar_pro import _build_gp5, _build_gpif_zip

pytestmark = pytest.mark.db


def _upload(client, headers, song_id, filename, data):
    return client.post(
        f"{helpers.API}/admin/songs/{song_id}/files/midi",
        files={"file": (filename, data, "application/octet-stream")},
        headers=headers,
    )


def _download(client, headers, song_id, file_id):
    return client.get(
        f"{helpers.API}/admin/songs/{song_id}/files/{file_id}/download",
        headers=headers,
    )


def test_upload_gp5_is_stored_as_active_midi(db_client, db_session, admin_user):
    song = helpers.create_song(db_client, admin_user["headers"])
    version_before = song["version"]

    response = _upload(
        db_client,
        admin_user["headers"],
        song["id"],
        "chart.gp5",
        _build_gp5(
            notes=[
                (3, 1, guitarpro.NoteType.normal, None),
                (5, 2, guitarpro.NoteType.dead, None),
            ]
        ),
    )
    assert response.status_code == 201, response.text
    uploaded = response.json()
    assert uploaded["role"] == "midi"
    assert uploaded["content_type"] == "audio/midi"
    assert uploaded["is_active"] is True
    assert uploaded["size_bytes"] > 0

    detail = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}",
        headers=admin_user["headers"],
    ).json()
    assert detail["version"] == version_before + 1
    assert detail["assets"]["midi"]["id"] == uploaded["id"]

    downloaded = _download(
        db_client, admin_user["headers"], song["id"], uploaded["id"]
    )
    assert downloaded.status_code == 200, downloaded.text
    assert downloaded.content[:4] == b"MThd"
    parsed = parse_midi(downloaded.content)
    assert parsed["note_count"] == 2
    # The second note is the dead note: velocity 1 is the reserved marker.
    assert parsed["notes"][1]["velocity"] == 1


def test_upload_gp7_zip_is_converted(db_client, db_session, admin_user):
    song = helpers.create_song(db_client, admin_user["headers"])

    response = _upload(
        db_client,
        admin_user["headers"],
        song["id"],
        "chart.gp",
        _build_gpif_zip(tempo=144),
    )
    assert response.status_code == 201, response.text
    uploaded = response.json()

    downloaded = _download(
        db_client, admin_user["headers"], song["id"], uploaded["id"]
    )
    parsed = parse_midi(downloaded.content)
    assert parsed["bpm"] == pytest.approx(144.0)
    assert parsed["note_count"] == 2
    assert [note["velocity"] for note in parsed["notes"]] == [90, 1]


def test_gpx_upload_is_rejected_with_clear_message(db_client, db_session, admin_user):
    song = helpers.create_song(db_client, admin_user["headers"])

    response = _upload(
        db_client,
        admin_user["headers"],
        song["id"],
        "old.gpx",
        b"BCFZ\x04\x10\x01\x00",
    )
    assert response.status_code == 415, response.text
    detail = response.json()["detail"]
    assert ".gp5" in detail
    assert ".gp" in detail


def test_unknown_extension_is_rejected(db_client, db_session, admin_user):
    song = helpers.create_song(db_client, admin_user["headers"])
    response = _upload(
        db_client,
        admin_user["headers"],
        song["id"],
        "chart.txt",
        b"hello",
    )
    assert response.status_code == 415, response.text


def test_corrupt_gp5_upload_is_rejected_with_422(db_client, db_session, admin_user):
    song = helpers.create_song(db_client, admin_user["headers"])
    response = _upload(
        db_client,
        admin_user["headers"],
        song["id"],
        "chart.gp5",
        b"not a guitar pro file",
    )
    assert response.status_code == 422, response.text
    assert "Guitar Pro" in response.json()["detail"]


def test_gp_upload_archives_the_previous_midi(db_client, db_session, admin_user):
    song = helpers.create_song(db_client, admin_user["headers"])
    first = _upload(
        db_client,
        admin_user["headers"],
        song["id"],
        "first.gp5",
        _build_gp5(notes=[(3, 1, guitarpro.NoteType.normal, None)]),
    )
    assert first.status_code == 201, first.text

    midi = helpers.build_midi_bytes(note=60)
    second = _upload(
        db_client,
        admin_user["headers"],
        song["id"],
        "second.mid",
        midi,
    )
    assert second.status_code == 201, second.text

    files = db_client.get(
        f"{helpers.API}/admin/songs/{song['id']}/files",
        headers=admin_user["headers"],
    ).json()
    roles = {item["id"]: item for item in files if item["role"] == "midi"}
    assert roles[first.json()["id"]]["is_active"] is False
    assert roles[second.json()["id"]]["is_active"] is True
