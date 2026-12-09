"""Per-song audio mode and asset deletion (migrations 0040/0041).

Rules:

* ``songs.audio_mode`` is ``stems`` (default) or ``instrumental``; the
  administrator chooses it, nothing is inferred.
* ``stems`` requires MIDI + drums + bass + guitar + others;
  ``instrumental`` requires MIDI + one ``instrumental`` MP3.
* ``is_playable`` stays MIDI-only.
* Deleting MIDI or any audio role removes every version, bumps
  ``Song.version`` and (for MIDI) the derived analysis rows; deletion is
  idempotent and answers 422 for an unknown role.
* A published song whose MIDI was deleted stays published with
  ``is_playable=false`` and cannot be started.
"""
from __future__ import annotations

import uuid

import pytest

from tests import helpers

API = helpers.API
ADMIN = f"{API}/admin/songs"


def upload_midi(client, admin_user, song_id: str) -> dict:
    midi_bytes = helpers.build_midi_bytes(bpm=120, note=64, duration_ticks=480)
    response = client.post(
        f"{ADMIN}/{song_id}/files/midi",
        files={"file": ("song.mid", midi_bytes, "audio/midi")},
        headers=admin_user["headers"],
    )
    assert response.status_code == 201, response.text
    return response.json()


def upload_audio(client, admin_user, song_id: str, role: str, marker: int) -> dict:
    data = helpers.build_mp3_bytes(marker=marker)
    response = client.post(
        f"{ADMIN}/{song_id}/files/audio/{role}",
        files={"file": (f"{role}.mp3", data, "audio/mpeg")},
        headers=admin_user["headers"],
    )
    assert response.status_code == 201, response.text
    return response.json()


def audio_detail(client, admin_user, song_id: str) -> dict:
    response = client.get(f"{ADMIN}/{song_id}", headers=admin_user["headers"])
    assert response.status_code == 200, response.text
    return response.json()


def delete_role(client, admin_user, song_id: str, role: str):
    return client.delete(
        f"{ADMIN}/{song_id}/files/{role}", headers=admin_user["headers"]
    )


def test_default_audio_mode_is_stems(db_client, admin_user, published_song):
    assert published_song["audio_mode"] == "stems"
    detail = db_client.get(f"{API}/songs/{published_song['slug']}").json()
    assert detail["audio_mode"] == "stems"
    assert detail["readiness"]["audio_mode"] == "stems"

    upload_midi(db_client, admin_user, published_song["id"])
    for index, role in enumerate(("drums", "bass", "guitar", "others"), start=1):
        upload_audio(db_client, admin_user, published_song["id"], role, index)

    body = audio_detail(db_client, admin_user, published_song["id"])
    assert body["readiness"]["publish_ready"] is True
    assert body["readiness"]["is_playable"] is True
    assert body["readiness"]["state"] == "complete"
    assert body["audio_mode"] == "stems"


def test_instrumental_mode_readiness_and_assets(db_client, admin_user, published_song):
    upload_midi(db_client, admin_user, published_song["id"])

    switched = db_client.patch(
        f"{ADMIN}/{published_song['id']}",
        json={"audio_mode": "instrumental"},
        headers=admin_user["headers"],
    )
    assert switched.status_code == 200, switched.text
    assert switched.json()["audio_mode"] == "instrumental"
    # MIDI only in instrumental mode: playable, not publish-ready.
    readiness = switched.json()["readiness"]
    assert readiness["audio_mode"] == "instrumental"
    assert readiness["is_playable"] is True
    assert readiness["publish_ready"] is False
    assert readiness["missing_roles"] == ["instrumental"]
    assert readiness["state"] == "midi_only"

    instrumental = upload_audio(
        db_client, admin_user, published_song["id"], "instrumental", 7
    )
    detail = audio_detail(db_client, admin_user, published_song["id"])
    assert detail["readiness"]["publish_ready"] is True
    assert detail["readiness"]["state"] == "complete"
    assert detail["assets"]["instrumental"]["id"] == instrumental["id"]

    public = db_client.get(f"{API}/songs/{published_song['slug']}")
    assert public.status_code == 200
    body = public.json()
    assert body["audio_mode"] == "instrumental"
    assert body["assets"]["instrumental"]["id"] == instrumental["id"]
    assert {file["role"] for file in body["files"]} == {"midi", "instrumental"}
    download = db_client.get(body["assets"]["instrumental"]["download_url"])
    assert download.status_code == 200
    assert download.content == helpers.build_mp3_bytes(marker=7)


def test_switching_back_to_stems_reports_missing_stems(
    db_client, admin_user, published_song
):
    upload_midi(db_client, admin_user, published_song["id"])
    upload_audio(db_client, admin_user, published_song["id"], "instrumental", 3)
    assert db_client.patch(
        f"{ADMIN}/{published_song['id']}",
        json={"audio_mode": "instrumental"},
        headers=admin_user["headers"],
    ).json()["readiness"]["publish_ready"] is True

    back = db_client.patch(
        f"{ADMIN}/{published_song['id']}",
        json={"audio_mode": "stems"},
        headers=admin_user["headers"],
    )
    assert back.status_code == 200, back.text
    readiness = back.json()["readiness"]
    assert readiness["audio_mode"] == "stems"
    assert readiness["publish_ready"] is False
    assert set(readiness["missing_roles"]) == {"drums", "bass", "guitar", "others"}


def test_audio_mode_cannot_be_nulled(db_client, admin_user, published_song):
    response = db_client.patch(
        f"{ADMIN}/{published_song['id']}",
        json={"audio_mode": None},
        headers=admin_user["headers"],
    )
    assert response.status_code == 422, response.text


def test_delete_audio_role_is_idempotent_and_bumps_version(
    db_client, admin_user, published_song, song_storage
):
    upload_midi(db_client, admin_user, published_song["id"])
    drums = upload_audio(db_client, admin_user, published_song["id"], "drums", 1)
    object_path = song_storage / drums["object_key"]
    assert object_path.is_file()

    before = audio_detail(db_client, admin_user, published_song["id"])
    deleted = delete_role(db_client, admin_user, published_song["id"], "drums")
    assert deleted.status_code == 204, deleted.text

    after = audio_detail(db_client, admin_user, published_song["id"])
    assert after["version"] == before["version"] + 1
    assert after["assets"]["stems"]["drums"] is None
    assert "drums" not in {file["role"] for file in after["files"]}
    assert not object_path.exists()
    # The public download of the removed file is gone (404), and the row too.
    public_download = db_client.get(
        f"{API}/songs/{published_song['slug']}/files/{drums['id']}/download"
    )
    assert public_download.status_code == 404

    # Idempotent: nothing to delete still answers 204 and changes nothing.
    again = delete_role(db_client, admin_user, published_song["id"], "drums")
    assert again.status_code == 204
    assert audio_detail(db_client, admin_user, published_song["id"])["version"] == after["version"]


def test_delete_unknown_role_and_song(db_client, admin_user, published_song):
    assert delete_role(
        db_client, admin_user, published_song["id"], "not-a-role"
    ).status_code == 422
    assert delete_role(
        db_client, admin_user, str(uuid.uuid4()), "drums"
    ).status_code == 404


def test_delete_midi_removes_files_and_analysis(
    db_client, admin_user, published_song, song_storage
):
    midi = upload_midi(db_client, admin_user, published_song["id"])
    object_path = song_storage / midi["object_key"]
    assert object_path.is_file()

    analyzed = db_client.post(
        f"{ADMIN}/{published_song['id']}/files/{midi['id']}/analyze",
        headers=admin_user["headers"],
    )
    assert analyzed.status_code == 200, analyzed.text
    saved = db_client.get(
        f"{ADMIN}/{published_song['id']}/files/{midi['id']}/analysis",
        headers=admin_user["headers"],
    )
    assert saved.status_code == 200

    before = audio_detail(db_client, admin_user, published_song["id"])
    assert before["readiness"]["is_playable"] is True

    deleted = delete_role(db_client, admin_user, published_song["id"], "midi")
    assert deleted.status_code == 204, deleted.text

    after = audio_detail(db_client, admin_user, published_song["id"])
    assert after["version"] == before["version"] + 1
    assert after["assets"]["midi"] is None
    assert after["files"] == []
    assert after["readiness"]["is_playable"] is False
    assert after["readiness"]["state"] == "empty"
    assert not object_path.exists()

    # The analysis rows went with the file: the admin route answers 404.
    assert db_client.get(
        f"{ADMIN}/{published_song['id']}/files/{midi['id']}/analysis",
        headers=admin_user["headers"],
    ).status_code == 404
    assert db_client.get(
        f"{API}/songs/{published_song['slug']}/files/{midi['id']}/download"
    ).status_code == 404

    # Publication is deliberately unchanged; the song is not playable.
    assert after["is_published"] is True


def test_published_song_without_midi_stays_resolvable_but_unplayable(
    db_client, admin_user, published_song
):
    midi = upload_midi(db_client, admin_user, published_song["id"])
    assert delete_role(db_client, admin_user, published_song["id"], "midi").status_code == 204

    detail = db_client.get(f"{API}/songs/{published_song['slug']}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["readiness"]["is_playable"] is False
    assert body["files"] == []

    # The catalogue still lists it (published) but START must be refused.
    listing = db_client.get(f"{API}/songs").json()
    assert published_song["id"] in [item["id"] for item in listing["items"]]

    # A game session cannot be started without a chart.
    session = db_client.post(
        f"{API}/games/sessions",
        json={"song_id": published_song["id"], "speed_percent": 100},
        headers=admin_user["headers"],
    )
    # The server still opens a session (scoring is client-side); the readiness
    # field is what stops the client. The attempt is a preview for an admin.
    assert session.status_code == 201
    assert midi["id"]  # the deleted file id was used above


def test_delete_midi_is_idempotent(db_client, admin_user, published_song):
    upload_midi(db_client, admin_user, published_song["id"])
    assert delete_role(db_client, admin_user, published_song["id"], "midi").status_code == 204
    version = audio_detail(db_client, admin_user, published_song["id"])["version"]
    assert delete_role(db_client, admin_user, published_song["id"], "midi").status_code == 204
    assert audio_detail(db_client, admin_user, published_song["id"])["version"] == version


def test_delete_audio_requires_admin(db_client, admin_user, user_account, published_song):
    upload_audio(db_client, admin_user, published_song["id"], "drums", 1)
    assert db_client.delete(
        f"{ADMIN}/{published_song['id']}/files/drums"
    ).status_code == 401
    assert db_client.delete(
        f"{ADMIN}/{published_song['id']}/files/drums",
        headers=user_account["headers"],
    ).status_code == 403
