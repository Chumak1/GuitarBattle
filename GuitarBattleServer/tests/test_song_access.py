"""Per-song tester access list (migration 0040).

Product rules pinned here (mirrors ``test_campaign_access.py``):

* an unpublished song is a **draft** and invisible to every player;
* a published song with an empty access list is public, anonymous included;
* a published song with testers is a **test** song: only the listed accounts
  (and administrators) see it, fetch its files and can play it;
* everybody else gets **404**, never 403, on every public song route;
* a test song never leaks into public aggregates or duel song selection;
* the catalogue/detail/download are authenticated whenever a token is sent, and
  an invalid token answers 401 so the client can refresh instead of silently
  losing its test songs.
"""
from __future__ import annotations

import uuid

import pytest

from tests import helpers

API = helpers.API
ADMIN = f"{API}/admin/songs"
USERS_ADMIN = f"{API}/admin/users"

ACCESS_USER_KEYS = {"id", "username", "display_name", "avatar"}


def upload_midi(client, admin_user, song_id: str) -> dict:
    midi_bytes = helpers.build_midi_bytes(bpm=120, note=64, duration_ticks=480)
    response = client.post(
        f"{ADMIN}/{song_id}/files/midi",
        files={"file": ("song.mid", midi_bytes, "audio/midi")},
        headers=admin_user["headers"],
    )
    assert response.status_code == 201, response.text
    return response.json()


def add_access(client, admin_user, song_id: str, user_ids: list[str]):
    return client.post(
        f"{ADMIN}/{song_id}/access",
        json={"user_ids": user_ids},
        headers=admin_user["headers"],
    )


def remove_access(client, admin_user, song_id: str, user_id: str):
    return client.delete(
        f"{ADMIN}/{song_id}/access/{user_id}",
        headers=admin_user["headers"],
    )


def catalogue_ids(client, headers: dict | None = None, **params) -> list[str]:
    response = client.get(f"{API}/songs", params=params, headers=headers or {})
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


def prepare_song(client, admin_user, *, published: bool) -> dict:
    song = helpers.create_song(client, admin_user["headers"])
    if published:
        song = {**song, **helpers.publish_song(client, admin_user["headers"], song["id"])}
    return song


# ---------------------------------------------------------------------------
# Draft
# ---------------------------------------------------------------------------
def test_draft_is_admin_only(db_client, admin_user, user_account):
    song = prepare_song(db_client, admin_user, published=False)
    upload_midi(db_client, admin_user, song["id"])

    assert catalogue_ids(db_client) == []
    assert catalogue_ids(db_client, user_account["headers"]) == []
    detail_url = f"{API}/songs/{song['slug']}"
    assert db_client.get(detail_url).status_code == 404
    assert db_client.get(detail_url, headers=user_account["headers"]).status_code == 404

    # The administrator sees the draft (and can preview it).
    assert catalogue_ids(
        db_client, admin_user["headers"], include_drafts="1"
    ) == [song["id"]]
    assert db_client.get(detail_url, headers=admin_user["headers"]).status_code == 200
    # ... but an admin token without the explicit preview flag keeps the public
    # catalogue: sending a token must never silently start leaking drafts.
    assert catalogue_ids(db_client, admin_user["headers"]) == []

    admin_detail = db_client.get(
        f"{ADMIN}/{song['id']}", headers=admin_user["headers"]
    ).json()
    assert admin_detail["status"] == "draft"
    assert admin_detail["access_count"] == 0
    assert admin_detail["access_users"] == []


# ---------------------------------------------------------------------------
# Test songs
# ---------------------------------------------------------------------------
def test_test_song_is_visible_only_to_testers(
    db_client, admin_user, user_account, second_user
):
    song = prepare_song(db_client, admin_user, published=True)
    song_id = song["id"]
    midi = upload_midi(db_client, admin_user, song_id)
    download_url = f"{API}/songs/{song['slug']}/files/{midi['id']}/download"

    # Published without testers: public.
    assert catalogue_ids(db_client) == [song_id]
    assert catalogue_ids(db_client, second_user["headers"]) == [song_id]
    assert db_client.get(download_url).status_code == 200

    granted = add_access(db_client, admin_user, song_id, [user_account["id"]])
    assert granted.status_code == 200, granted.text
    body = granted.json()
    assert body["status"] == "test"
    assert body["is_test"] is True
    assert body["access_count"] == 1
    assert [user["id"] for user in body["access_users"]] == [user_account["id"]]
    assert set(body["access_users"][0]) == ACCESS_USER_KEYS

    # The tester keeps the song, with an additive TEST marker.
    tester_list = db_client.get(f"{API}/songs", headers=user_account["headers"]).json()
    assert [item["id"] for item in tester_list["items"]] == [song_id]
    assert tester_list["items"][0]["is_test"] is True
    tester_detail = db_client.get(
        f"{API}/songs/{song['slug']}", headers=user_account["headers"]
    )
    assert tester_detail.status_code == 200
    assert tester_detail.json()["is_test"] is True
    assert tester_detail.json()["files"][0]["id"] == midi["id"]
    assert db_client.get(download_url, headers=user_account["headers"]).status_code == 200

    # Everybody else loses it: 404 on detail and download, never 403.
    assert catalogue_ids(db_client) == []
    assert catalogue_ids(db_client, second_user["headers"]) == []
    outsider_detail = db_client.get(
        f"{API}/songs/{song['slug']}", headers=second_user["headers"]
    )
    assert outsider_detail.status_code == 404
    assert db_client.get(download_url, headers=second_user["headers"]).status_code == 404
    assert db_client.get(download_url).status_code == 404


def test_unpublishing_hides_even_from_a_tester(db_client, admin_user, user_account):
    song = prepare_song(db_client, admin_user, published=True)
    assert add_access(
        db_client, admin_user, song["id"], [user_account["id"]]
    ).status_code == 200
    assert catalogue_ids(db_client, user_account["headers"]) == [song["id"]]

    unpublished = db_client.post(
        f"{ADMIN}/{song['id']}/unpublish", headers=admin_user["headers"]
    )
    assert unpublished.status_code == 200
    assert unpublished.json()["status"] == "draft"
    # The tester list survives; the status is a draft again.
    assert unpublished.json()["access_count"] == 1

    assert catalogue_ids(db_client, user_account["headers"]) == []
    assert db_client.get(
        f"{API}/songs/{song['slug']}", headers=user_account["headers"]
    ).status_code == 404


def test_removing_the_last_tester_makes_the_song_public(
    db_client, admin_user, user_account, second_user
):
    song = prepare_song(db_client, admin_user, published=True)
    assert add_access(
        db_client, admin_user, song["id"], [user_account["id"], second_user["id"]]
    ).status_code == 200

    removed = remove_access(db_client, admin_user, song["id"], user_account["id"])
    assert removed.status_code == 200, removed.text
    assert removed.json()["access_count"] == 1
    assert removed.json()["status"] == "test"
    assert catalogue_ids(db_client, user_account["headers"]) == []
    assert catalogue_ids(db_client, second_user["headers"]) == [song["id"]]

    last = remove_access(db_client, admin_user, song["id"], second_user["id"])
    assert last.status_code == 200, last.text
    assert last.json()["status"] == "published"
    assert last.json()["access_count"] == 0
    assert catalogue_ids(db_client) == [song["id"]]


def test_access_list_is_idempotent_and_validates_ids(
    db_client, admin_user, user_account, second_user
):
    song = prepare_song(db_client, admin_user, published=True)
    song_id = song["id"]

    first = add_access(db_client, admin_user, song_id, [user_account["id"], user_account["id"]])
    assert first.status_code == 200, first.text
    assert first.json()["access_count"] == 1

    assert add_access(db_client, admin_user, song_id, [user_account["id"]]).json()[
        "access_count"
    ] == 1
    assert add_access(db_client, admin_user, song_id, []).json()["access_count"] == 1

    missing = str(uuid.uuid4())
    rejected = add_access(db_client, admin_user, song_id, [second_user["id"], missing])
    assert rejected.status_code == 404
    assert "unknown user" in rejected.text.lower()
    detail = db_client.get(f"{ADMIN}/{song_id}", headers=admin_user["headers"]).json()
    assert detail["access_count"] == 1

    assert remove_access(
        db_client, admin_user, song_id, second_user["id"]
    ).status_code == 404

    ghost = str(uuid.uuid4())
    assert add_access(db_client, admin_user, ghost, [user_account["id"]]).status_code == 404
    assert remove_access(db_client, admin_user, ghost, user_account["id"]).status_code == 404


def test_access_endpoints_require_admin(db_client, admin_user, user_account):
    song = prepare_song(db_client, admin_user, published=True)

    assert db_client.post(
        f"{ADMIN}/{song['id']}/access", json={"user_ids": [user_account["id"]]}
    ).status_code == 401
    assert add_access(
        db_client, user_account, song["id"], [user_account["id"]]
    ).status_code == 403
    assert remove_access(
        db_client, user_account, song["id"], user_account["id"]
    ).status_code == 403


# ---------------------------------------------------------------------------
# Stale token: 401 instead of silent anonymous
# ---------------------------------------------------------------------------
def test_broken_token_on_song_reads_is_401(db_client):
    """A tester must not silently lose the song to an expired token."""
    response = db_client.get(
        f"{API}/songs", headers={"Authorization": "Bearer not-a-jwt"}
    )
    assert response.status_code == 401
    assert (
        db_client.get(
            f"{API}/songs/unknown-slug",
            headers={"Authorization": "Bearer not-a-jwt"},
        ).status_code
        == 401
    )
    # A request without a header stays anonymous and public.
    assert db_client.get(f"{API}/songs").status_code == 200


# ---------------------------------------------------------------------------
# Aggregates and duel selection
# ---------------------------------------------------------------------------
def test_test_song_does_not_leak_into_the_song_leaderboard(
    db_client, admin_user, user_account
):
    song = prepare_song(db_client, admin_user, published=True)
    assert add_access(
        db_client, admin_user, song["id"], [user_account["id"]]
    ).status_code == 200

    session = db_client.post(
        f"{API}/games/sessions",
        json={"song_id": song["id"], "speed_percent": 100},
        headers=user_account["headers"],
    )
    assert session.status_code == 201, session.text
    finish = db_client.post(
        f"{API}/games/sessions/{session.json()['id']}/finish",
        json={
            "score_points": 1200,
            "accuracy_percent": 97.5,
            "max_combo": 42,
            "perfect_count": 40,
            "good_count": 2,
            "miss_count": 1,
            "completion_percent": 100.0,
            "notes_total": 100,
            "notes_played": 100,
        },
        headers=user_account["headers"],
    )
    assert finish.status_code == 200, finish.text
    # A test attempt is not ranked.
    assert finish.json()["xp_earned"] == 0

    public_board = db_client.get(f"{API}/leaderboard", params={"song_slug": song["slug"]})
    assert public_board.status_code == 200
    assert public_board.json()["items"] == []


def test_test_song_cannot_be_selected_for_a_public_duel(
    db_client, admin_user, user_account, second_user
):
    song = prepare_song(db_client, admin_user, published=True)
    assert add_access(
        db_client, admin_user, song["id"], [user_account["id"]]
    ).status_code == 200

    created = db_client.post(
        f"{API}/duels/lobbies",
        json={"name": helpers.unique("lobby")},
        headers=second_user["headers"],
    )
    assert created.status_code == 201, created.text
    lobby_id = created.json()["lobby_id"]

    refused = db_client.post(
        f"{API}/duels/lobbies/{lobby_id}/song",
        json={"song_id": song["id"]},
        headers=second_user["headers"],
    )
    assert refused.status_code == 422, refused.text
    detail = refused.json()["detail"]
    assert (detail.get("code") if isinstance(detail, dict) else detail) == "song_not_published"

    tester_lobby = db_client.post(
        f"{API}/duels/lobbies",
        json={"name": helpers.unique("lobby")},
        headers=user_account["headers"],
    )
    allowed = db_client.post(
        f"{API}/duels/lobbies/{tester_lobby.json()['lobby_id']}/song",
        json={"song_id": song["id"]},
        headers=user_account["headers"],
    )
    assert allowed.status_code == 200, allowed.text


# ---------------------------------------------------------------------------
# Tester picker search
# ---------------------------------------------------------------------------
def test_user_search_is_reusable_for_the_song_picker(
    db_client, admin_user, user_account
):
    response = db_client.get(
        f"{USERS_ADMIN}?search={user_account['username']}",
        headers=admin_user["headers"],
    )
    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["id"] for item in items] == [user_account["id"]]
    assert set(items[0]) == ACCESS_USER_KEYS
