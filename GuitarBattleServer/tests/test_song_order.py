"""Practice catalogue order: ``songs.sort_order`` (migration 0045).

Product rules pinned here:

* the game lists ``GET /songs`` items in the order the API returns them, so the
  server-side order *is* the Practice order; no client release is needed;
* the administrator writes it with ``PUT /admin/songs/order`` (dense ``0..n-1``,
  one transaction) and both lists — player and admin — follow
  ``(sort_order, created_at, id)``;
* a new song is appended (``max + 1``), so creating a draft never reshuffles the
  catalogue;
* ordering is presentation only: it never changes who can see a song, and it
  never bumps ``Song.version`` (no asset re-download for the players).
"""
from __future__ import annotations

import uuid

import pytest

from tests import helpers

API = helpers.API
ADMIN = f"{API}/admin/songs"

pytestmark = pytest.mark.db


def catalogue_slugs(db_client, headers: dict | None = None, **params) -> list[str]:
    response = db_client.get(
        f"{API}/songs", params={"limit": 100, **params}, headers=headers or {}
    )
    assert response.status_code == 200, response.text
    return [item["slug"] for item in response.json()["items"]]


def admin_list(db_client, admin_user, **params) -> dict:
    response = db_client.get(
        f"{ADMIN}",
        params={"limit": 200, **params},
        headers=admin_user["headers"],
    )
    assert response.status_code == 200, response.text
    return response.json()


def admin_slugs(db_client, admin_user, **params) -> list[str]:
    return [item["slug"] for item in admin_list(db_client, admin_user, **params)["items"]]


def put_order(db_client, admin_user, song_ids: list[str]):
    return db_client.put(
        f"{ADMIN}/order",
        json={"song_ids": song_ids},
        headers=admin_user["headers"],
    )


def published_song(db_client, admin_user, **overrides) -> dict:
    song = helpers.create_song(db_client, admin_user["headers"], **overrides)
    helpers.publish_song(db_client, admin_user["headers"], song["id"])
    return song


def three_published_songs(db_client, admin_user) -> list[dict]:
    return [
        published_song(db_client, admin_user, title=f"Order Song {name}")
        for name in ("A", "B", "C")
    ]


# ---------------------------------------------------------------------------
# Default order
# ---------------------------------------------------------------------------
def test_new_songs_are_appended_and_the_catalogue_follows_creation_order(
    db_client, admin_user
):
    songs = three_published_songs(db_client, admin_user)

    # Creation appends: positions grow by one per song and never collide.
    assert [song["sort_order"] for song in songs] == [1, 2, 3]
    assert catalogue_slugs(db_client) == [song["slug"] for song in songs]

    # The admin list is the very same order, so the panel edits what players see.
    assert admin_slugs(db_client, admin_user) == [song["slug"] for song in songs]

    # The position is exposed additively on the public items too.
    items = db_client.get(f"{API}/songs", params={"limit": 100}).json()["items"]
    assert [item["sort_order"] for item in items] == [1, 2, 3]


# ---------------------------------------------------------------------------
# Bulk reorder
# ---------------------------------------------------------------------------
def test_bulk_order_changes_the_player_and_the_admin_list(db_client, admin_user):
    first, second, third = three_published_songs(db_client, admin_user)

    response = put_order(
        db_client, admin_user, [third["id"], first["id"], second["id"]]
    )
    assert response.status_code == 200, response.text
    body = response.json()
    # The endpoint answers with the whole catalogue in the new order.
    assert [item["slug"] for item in body["items"]] == [
        third["slug"],
        first["slug"],
        second["slug"],
    ]
    assert [item["sort_order"] for item in body["items"]] == [0, 1, 2]
    assert body["total"] == 3
    assert body["offset"] == 0

    assert catalogue_slugs(db_client) == [
        third["slug"],
        first["slug"],
        second["slug"],
    ]
    assert admin_slugs(db_client, admin_user) == [
        third["slug"],
        first["slug"],
        second["slug"],
    ]

    # Stored densely: the next save can start from any subset and stay stable.
    assert [item["sort_order"] for item in admin_list(db_client, admin_user)["items"]] == [
        0,
        1,
        2,
    ]


def test_partial_order_leaves_unlisted_songs_alone(db_client, admin_user):
    first, second, third = three_published_songs(db_client, admin_user)

    response = put_order(db_client, admin_user, [second["id"], first["id"]])
    assert response.status_code == 200, response.text

    # ``second``/``first`` take positions 0/1, ``third`` keeps its 3, so the
    # untouched song stays last.
    assert catalogue_slugs(db_client) == [
        second["slug"],
        first["slug"],
        third["slug"],
    ]


def test_bulk_order_rejects_duplicates(db_client, admin_user):
    first, second, _ = three_published_songs(db_client, admin_user)

    duplicate = put_order(db_client, admin_user, [second["id"], first["id"], second["id"]])
    assert duplicate.status_code == 422, duplicate.text
    # Nothing was written: the catalogue is still in creation order.
    assert catalogue_slugs(db_client) == [first["slug"], second["slug"], _["slug"]]

    empty = db_client.put(
        f"{ADMIN}/order", json={"song_ids": []}, headers=admin_user["headers"]
    )
    assert empty.status_code == 422, empty.text


def test_bulk_order_rejects_unknown_ids_atomically(db_client, admin_user):
    first, second, third = three_published_songs(db_client, admin_user)
    before = admin_list(db_client, admin_user)["items"]

    unknown = str(uuid.uuid4())
    response = put_order(
        db_client, admin_user, [third["id"], unknown, first["id"], second["id"]]
    )
    assert response.status_code == 404, response.text
    assert unknown in response.json()["detail"]

    # The valid ids of the same request were not applied either: one transaction.
    assert catalogue_slugs(db_client) == [first["slug"], second["slug"], third["slug"]]
    after = admin_list(db_client, admin_user)["items"]
    assert [(item["id"], item["sort_order"]) for item in after] == [
        (item["id"], item["sort_order"]) for item in before
    ]


def test_bulk_order_requires_an_administrator(db_client, admin_user, user_account):
    first, second, _ = three_published_songs(db_client, admin_user)
    body = {"song_ids": [second["id"], first["id"]]}

    anonymous = db_client.put(f"{ADMIN}/order", json=body)
    assert anonymous.status_code == 401

    regular = db_client.put(
        f"{ADMIN}/order", json=body, headers=user_account["headers"]
    )
    assert regular.status_code == 403
    assert catalogue_slugs(db_client) == [first["slug"], second["slug"], _["slug"]]


# ---------------------------------------------------------------------------
# Single-song escape hatch (``PATCH``) — the bulk endpoint stays the source
# ---------------------------------------------------------------------------
def test_patch_sort_order_moves_one_song_without_bumping_its_version(
    db_client, admin_user
):
    first, second, third = three_published_songs(db_client, admin_user)
    version = third["version"]

    response = db_client.patch(
        f"{ADMIN}/{third['id']}",
        json={"sort_order": 0},
        headers=admin_user["headers"],
    )
    assert response.status_code == 200, response.text
    assert response.json()["sort_order"] == 0
    # Presentation only: the client keeps its cached assets.
    assert response.json()["version"] == version

    # A raw position writes just that number — no renumbering of the neighbours,
    # which is why the panel always saves through the bulk endpoint.
    assert admin_slugs(db_client, admin_user) == [
        third["slug"],
        first["slug"],
        second["slug"],
    ]

    null = db_client.patch(
        f"{ADMIN}/{third['id']}",
        json={"sort_order": None},
        headers=admin_user["headers"],
    )
    assert null.status_code == 422, null.text


# ---------------------------------------------------------------------------
# Ordering never changes visibility
# ---------------------------------------------------------------------------
def test_reorder_does_not_publish_a_draft_or_a_daily_song(
    db_client, admin_user
):
    public = published_song(db_client, admin_user, title="Public")
    draft = helpers.create_song(db_client, admin_user["headers"], title="Draft")
    daily = published_song(db_client, admin_user, title="Daily")
    helpers.schedule_daily(
        db_client,
        admin_user["headers"],
        0,
        daily["id"],
    )

    response = put_order(
        db_client, admin_user, [draft["id"], daily["id"], public["id"]]
    )
    assert response.status_code == 200, response.text
    # The admin list shows the requested order for every state...
    assert admin_slugs(db_client, admin_user) == [
        draft["slug"],
        daily["slug"],
        public["slug"],
    ]
    # ...while the player catalogue keeps its own visibility rules.
    assert catalogue_slugs(db_client) == [public["slug"]]
    # ``include_drafts`` adds drafts only; a Daily Challenge song stays out of
    # the ordinary catalogue (the client resolves it by slug instead).
    assert catalogue_slugs(db_client, admin_user["headers"], include_drafts="1") == [
        draft["slug"],
        public["slug"],
    ]


def test_admin_catalogue_follows_the_tester_list_like_any_player(
    db_client, admin_user, user_account
):
    """A test song follows the test-tower rule: being listed makes it visible.

    The admin keeps the list of testers of a song, so the admin account is a
    legitimate tester: the song must appear in *its* Practice catalogue without
    the ``include_drafts`` preview flag being involved at all.
    """
    song = published_song(db_client, admin_user, title="Admin verified")
    assert (
        db_client.post(
            f"{ADMIN}/{song['id']}/access",
            json={"user_ids": [admin_user["id"], user_account["id"]]},
            headers=admin_user["headers"],
        ).status_code
        == 200
    )

    # Listed administrator: visible with the plain catalogue request.
    assert catalogue_slugs(db_client, admin_user["headers"]) == [song["slug"]]
    # Listed player: visible too.
    assert catalogue_slugs(db_client, user_account["headers"]) == [song["slug"]]
    # The draft preview flag still returns everything (here: the same one song).
    assert catalogue_slugs(
        db_client, admin_user["headers"], include_drafts="1"
    ) == [song["slug"]]


def test_admin_not_listed_does_not_see_a_test_song_by_default(
    db_client, admin_user, user_account
):
    song = published_song(db_client, admin_user, title="Player only")
    db_client.post(
        f"{ADMIN}/{song['id']}/access",
        json={"user_ids": [user_account["id"]]},
        headers=admin_user["headers"],
    )

    # Not a tester: the admin account gets the player catalogue...
    assert catalogue_slugs(db_client, admin_user["headers"]) == []
    # ...and only the explicit preview flag reveals everything.
    assert catalogue_slugs(
        db_client, admin_user["headers"], include_drafts="1"
    ) == [song["slug"]]
    # Anonymous callers are unchanged.
    assert catalogue_slugs(db_client) == []


def test_a_draft_stays_hidden_even_when_the_admin_is_listed_on_it(
    db_client, admin_user
):
    draft = helpers.create_song(db_client, admin_user["headers"], title="Draft tester")
    db_client.post(
        f"{ADMIN}/{draft['id']}/access",
        json={"user_ids": [admin_user["id"]]},
        headers=admin_user["headers"],
    )

    # Being listed on a draft does not publish it: ``is_published`` is required.
    assert catalogue_slugs(db_client, admin_user["headers"]) == []
    assert catalogue_slugs(db_client) == []
    assert catalogue_slugs(
        db_client, admin_user["headers"], include_drafts="1"
    ) == [draft["slug"]]
