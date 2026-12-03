"""Campaign publication and the tester access list (migration 0038).

Product rules pinned here:

* a new tower is a **draft** and invisible to every player;
* a published tower with an empty access list is visible to everyone,
  anonymous callers included;
* a published tower with an access list is visible only to the listed accounts —
  everyone else gets no catalogue entry and a **404** (never 403) on every game
  endpoint, so a closed tower cannot be probed;
* unpublishing or removing the last tester hides it from that account on the
  very next request (nothing is cached);
* the administrator sees and edits everything regardless of the flags;
* the public payload keeps exactly its old shape: the publication fields are
  admin-only.
"""
from __future__ import annotations

import uuid

import pytest

from tests import helpers

API = helpers.API
ADMIN = f"{API}/admin/campaigns"
PUBLIC = f"{API}/campaigns"
USERS_ADMIN = f"{API}/admin/users"
CHARACTERS_ADMIN = f"{API}/admin/ui-levels"

#: A PNG header with a 64x32 canvas: the upload route validates the signature and
#: the 4x2 pose grid (width = 2 x height), not the pixel data.
PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\x0dIHDR"
    b"\x00\x00\x00\x40\x00\x00\x00\x20\x08\x06\x00\x00\x00"
    b"\x00\x00\x00\x00"
)

#: Public payload (unchanged by the publication feature).
PUBLIC_KEYS = {
    "id",
    "name",
    "bot_level",
    "song_count",
    "songs",
    "reward_character_id",
    "reward_character_name",
    "reward_condition",
    "cover_image_url",
    "description",
    "is_elite",
    "created_at",
    "updated_at",
}
ACCESS_USER_KEYS = {"id", "username", "display_name", "avatar"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def create_tower(
    client, admin_user, *, published: bool = False, name: str | None = None
) -> dict:
    """Create a one-stage tower through the admin API.

    ``published=False`` keeps the migration-0038 default (a draft); the stage is
    a published song, so the only reason the tower can be missing from
    ``GET /campaigns`` is the publication rule itself.
    """
    payload = {
        "name": name or helpers.unique("Tower"),
        "bot_level": 1,
        "is_published": published,
    }
    created = client.post(ADMIN, json=payload, headers=admin_user["headers"])
    assert created.status_code == 201, created.text
    campaign = created.json()

    song = helpers.create_song(client, admin_user["headers"])
    helpers.publish_song(client, admin_user["headers"], song["id"])
    updated = client.put(
        f"{ADMIN}/{campaign['id']}/songs",
        json={"songs": [{"song_id": song["id"]}]},
        headers=admin_user["headers"],
    )
    assert updated.status_code == 200, updated.text
    return updated.json()


def public_ids(client, headers: dict | None = None) -> list[str]:
    response = client.get(PUBLIC, headers=headers or {})
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


def progress_ids(client, headers: dict) -> list[str]:
    response = client.get(f"{PUBLIC}/progress", headers=headers)
    assert response.status_code == 200, response.text
    return [item["campaign_id"] for item in response.json()["items"]]


def add_access(client, admin_user, campaign_id: str, user_ids: list[str]):
    return client.post(
        f"{ADMIN}/{campaign_id}/access",
        json={"user_ids": user_ids},
        headers=admin_user["headers"],
    )


def remove_access(client, admin_user, campaign_id: str, user_id: str):
    return client.delete(
        f"{ADMIN}/{campaign_id}/access/{user_id}",
        headers=admin_user["headers"],
    )


def report_progress(client, headers, campaign_id: str, best_stage: int = 1):
    return client.post(
        f"{PUBLIC}/{campaign_id}/progress",
        json={"best_stage": best_stage},
        headers=headers,
    )


def reset_run(client, headers, campaign_id: str):
    return client.post(f"{PUBLIC}/{campaign_id}/reset", headers=headers)


def stage_result(client, headers, campaign_id: str, position: int = 0):
    payload = {
        "run_id": str(uuid.uuid4()),
        "won": True,
        "score_points": 400,
        "accuracy_percent": 90.0,
        "perfect_count": 90,
        "great_count": 0,
        "good_count": 0,
        "miss_count": 0,
        "completion_percent": 100.0,
        "notes_total": 100,
        "notes_played": 100,
    }
    return client.post(
        f"{PUBLIC}/{campaign_id}/stages/{position}/result",
        json=payload,
        headers=headers,
    )


def assert_player_endpoints_hidden(client, headers, campaign_id: str) -> None:
    """Every game endpoint answers 404 (not 403) for an inaccessible tower."""
    assert report_progress(client, headers, campaign_id).status_code == 404
    assert reset_run(client, headers, campaign_id).status_code == 404
    assert stage_result(client, headers, campaign_id).status_code == 404
    assert campaign_id not in progress_ids(client, headers)


# ---------------------------------------------------------------------------
# Drafts
# ---------------------------------------------------------------------------
def test_new_tower_is_a_draft_and_hidden_from_players(
    db_client, admin_user, user_account
):
    campaign = create_tower(db_client, admin_user, published=False)

    assert campaign["is_published"] is False
    assert campaign["status"] == "draft"
    assert campaign["access_count"] == 0
    assert campaign["access_users"] == []

    assert public_ids(db_client) == []
    assert public_ids(db_client, user_account["headers"]) == []
    assert campaign["id"] not in progress_ids(db_client, user_account["headers"])
    assert_player_endpoints_hidden(
        db_client, user_account["headers"], campaign["id"]
    )

    # The administrator still sees the draft in the admin list and can edit it.
    listed = db_client.get(ADMIN, headers=admin_user["headers"]).json()["items"]
    assert [item["id"] for item in listed] == [campaign["id"]]
    assert listed[0]["status"] == "draft"
    assert listed[0]["is_published"] is False
    assert listed[0]["access_count"] == 0


def test_publishing_a_draft_opens_it_to_everyone(db_client, admin_user, user_account):
    campaign = create_tower(db_client, admin_user, published=False)
    assert public_ids(db_client) == []

    published = helpers.publish_campaign(
        db_client, admin_user["headers"], campaign["id"]
    )
    assert published["is_published"] is True
    assert published["status"] == "published"
    assert published["access_count"] == 0

    assert public_ids(db_client) == [campaign["id"]]
    assert public_ids(db_client, user_account["headers"]) == [campaign["id"]]
    assert report_progress(
        db_client, user_account["headers"], campaign["id"]
    ).status_code == 200


def test_public_payload_keeps_its_documented_shape(db_client, admin_user):
    """Publication fields are admin-only: an older client still parses this."""
    campaign = create_tower(db_client, admin_user, published=True)
    item = db_client.get(PUBLIC).json()["items"][0]
    assert item["id"] == campaign["id"]
    assert set(item) == PUBLIC_KEYS

    # A broken token on a public read is treated as anonymous, never as 401.
    broken = db_client.get(PUBLIC, headers={"Authorization": "Bearer not-a-jwt"})
    assert broken.status_code == 200
    assert [item["id"] for item in broken.json()["items"]] == [campaign["id"]]


# ---------------------------------------------------------------------------
# Test towers
# ---------------------------------------------------------------------------
def test_test_tower_is_visible_only_to_listed_accounts(
    db_client, admin_user, user_account, second_user
):
    campaign = create_tower(db_client, admin_user, published=True)
    campaign_id = campaign["id"]

    # Published with an empty list: visible to anonymous and signed-in players.
    assert public_ids(db_client) == [campaign_id]
    assert public_ids(db_client, second_user["headers"]) == [campaign_id]

    granted = add_access(db_client, admin_user, campaign_id, [user_account["id"]])
    assert granted.status_code == 200, granted.text
    body = granted.json()
    assert body["status"] == "test"
    assert body["access_count"] == 1
    assert [user["id"] for user in body["access_users"]] == [user_account["id"]]
    assert set(body["access_users"][0]) == ACCESS_USER_KEYS
    assert body["access_users"][0]["username"] == user_account["username"]

    # Listed account keeps the tower; everybody else loses it, including the
    # anonymous landing page.
    assert public_ids(db_client, user_account["headers"]) == [campaign_id]
    assert public_ids(db_client, second_user["headers"]) == []
    assert public_ids(db_client) == []

    # … and every game endpoint of the closed tower answers 404, not 403.
    assert_player_endpoints_hidden(
        db_client, second_user["headers"], campaign_id
    )

    # The tester can actually play it.
    assert report_progress(
        db_client, user_account["headers"], campaign_id
    ).status_code == 200
    assert campaign_id in progress_ids(db_client, user_account["headers"])

    # The progress list of an outsider stays empty as well.
    assert progress_ids(db_client, second_user["headers"]) == []


def test_unpublishing_hides_the_tower_even_from_a_tester(
    db_client, admin_user, user_account
):
    campaign = create_tower(db_client, admin_user, published=True)
    campaign_id = campaign["id"]
    assert add_access(
        db_client, admin_user, campaign_id, [user_account["id"]]
    ).status_code == 200
    assert public_ids(db_client, user_account["headers"]) == [campaign_id]

    unpublished = helpers.publish_campaign(
        db_client, admin_user["headers"], campaign_id, published=False
    )
    assert unpublished["is_published"] is False
    # The tester list survives the unpublish; the status is "draft" again.
    assert unpublished["access_count"] == 1
    assert unpublished["status"] == "draft"

    assert public_ids(db_client, user_account["headers"]) == []
    assert_player_endpoints_hidden(
        db_client, user_account["headers"], campaign_id
    )


def test_removing_a_tester_hides_the_tower_immediately(
    db_client, admin_user, user_account, second_user
):
    campaign = create_tower(db_client, admin_user, published=True)
    campaign_id = campaign["id"]
    assert add_access(
        db_client,
        admin_user,
        campaign_id,
        [user_account["id"], second_user["id"]],
    ).status_code == 200
    assert public_ids(db_client, user_account["headers"]) == [campaign_id]

    removed = remove_access(
        db_client, admin_user, campaign_id, user_account["id"]
    )
    assert removed.status_code == 200, removed.text
    assert removed.json()["access_count"] == 1
    # Still a test tower: the second account keeps its access.
    assert removed.json()["status"] == "test"
    assert public_ids(db_client, user_account["headers"]) == []
    assert public_ids(db_client, second_user["headers"]) == [campaign_id]
    assert_player_endpoints_hidden(
        db_client, user_account["headers"], campaign_id
    )

    # Removing the last tester makes the published tower public again.
    last = remove_access(db_client, admin_user, campaign_id, second_user["id"])
    assert last.status_code == 200, last.text
    assert last.json()["status"] == "published"
    assert last.json()["access_count"] == 0
    assert public_ids(db_client) == [campaign_id]


def test_access_list_is_idempotent_and_validates_ids(
    db_client, admin_user, user_account, second_user
):
    campaign = create_tower(db_client, admin_user, published=True)
    campaign_id = campaign["id"]

    first = add_access(
        db_client, admin_user, campaign_id, [user_account["id"], user_account["id"]]
    )
    assert first.status_code == 200, first.text
    assert first.json()["access_count"] == 1

    # Repeating the request changes nothing.
    second = add_access(db_client, admin_user, campaign_id, [user_account["id"]])
    assert second.status_code == 200, second.text
    assert second.json()["access_count"] == 1

    # An empty batch is a no-op that answers the current list.
    empty = add_access(db_client, admin_user, campaign_id, [])
    assert empty.status_code == 200, empty.text
    assert empty.json()["access_count"] == 1

    # An unknown id rejects the whole request and writes nothing.
    missing = str(uuid.uuid4())
    rejected = add_access(
        db_client, admin_user, campaign_id, [second_user["id"], missing]
    )
    assert rejected.status_code == 404, rejected.text
    assert "unknown user" in rejected.text.lower()
    detail = db_client.get(f"{ADMIN}/{campaign_id}", headers=admin_user["headers"])
    assert detail.json()["access_count"] == 1

    # Removing somebody who is not listed is a 404, not a silent success.
    assert remove_access(
        db_client, admin_user, campaign_id, second_user["id"]
    ).status_code == 404

    # Unknown campaign → 404 on both routes.
    ghost = str(uuid.uuid4())
    assert add_access(db_client, admin_user, ghost, [user_account["id"]]).status_code == 404
    assert remove_access(db_client, admin_user, ghost, user_account["id"]).status_code == 404


def test_access_endpoints_require_admin(db_client, admin_user, user_account):
    campaign = create_tower(db_client, admin_user, published=True)
    campaign_id = campaign["id"]

    assert db_client.post(
        f"{ADMIN}/{campaign_id}/access", json={"user_ids": [user_account["id"]]}
    ).status_code == 401
    assert add_access(
        db_client, user_account, campaign_id, [user_account["id"]]
    ).status_code == 403
    assert db_client.delete(
        f"{ADMIN}/{campaign_id}/access/{user_account['id']}",
        headers=user_account["headers"],
    ).status_code == 403
    # Nothing was granted by the rejected calls.
    detail = db_client.get(f"{ADMIN}/{campaign_id}", headers=admin_user["headers"])
    assert detail.json()["access_count"] == 0


def test_draft_reward_is_not_advertised_through_the_character_catalogue(
    db_client, admin_user, user_account
):
    """A closed tower must not leak through the reward text of its character."""
    created = db_client.post(
        CHARACTERS_ADMIN,
        data={"name": "Vesper"},
        files={"file": ("sheet.png", PNG_BYTES, "image/png")},
        headers=admin_user["headers"],
    )
    assert created.status_code == 201, created.text
    character_id = created.json()["id"]

    payload = {
        "name": helpers.unique("RewardTower"),
        "bot_level": 1,
        "reward_character_id": character_id,
    }
    campaign = db_client.post(ADMIN, json=payload, headers=admin_user["headers"])
    assert campaign.status_code == 201, campaign.text
    campaign_id = campaign.json()["id"]

    def reward_of(headers=None) -> dict:
        response = db_client.get(f"{API}/characters", headers=headers or {})
        assert response.status_code == 200, response.text
        return next(item for item in response.json() if item["name"] == "Vesper")

    # Draft: the character is visible, but the tower behind it is not.
    assert reward_of()["unlock_campaign_id"] is None
    assert reward_of()["unlock_campaign_name"] is None

    helpers.publish_campaign(db_client, admin_user["headers"], campaign_id)
    assert reward_of()["unlock_campaign_id"] == campaign_id

    # Test tower: only the listed account learns about it.
    assert add_access(
        db_client, admin_user, campaign_id, [user_account["id"]]
    ).status_code == 200
    assert reward_of(user_account["headers"])["unlock_campaign_id"] == campaign_id
    assert reward_of()["unlock_campaign_id"] is None


# ---------------------------------------------------------------------------
# Administrator view
# ---------------------------------------------------------------------------
def test_admin_sees_and_edits_unpublished_towers(
    db_client, admin_user, user_account, second_user
):
    draft = create_tower(db_client, admin_user, published=False)
    draft_id = draft["id"]

    # The admin's own catalogue (the client sends its token) shows the draft.
    assert public_ids(db_client, admin_user["headers"]) == [draft_id]
    # … and the admin can play it before it is handed to testers.
    assert report_progress(
        db_client, admin_user["headers"], draft_id
    ).status_code == 200

    card = db_client.get(f"{ADMIN}/{draft_id}", headers=admin_user["headers"])
    assert card.status_code == 200, card.text
    assert card.json()["is_published"] is False
    assert card.json()["status"] == "draft"
    assert card.json()["access_users"] == []

    patched = db_client.patch(
        f"{ADMIN}/{draft_id}",
        json={"is_published": True, "description": "Ready for testers"},
        headers=admin_user["headers"],
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["is_published"] is True
    assert patched.json()["status"] == "published"

    assert add_access(
        db_client, admin_user, draft_id, [second_user["id"]]
    ).status_code == 200
    detail = db_client.get(f"{ADMIN}/{draft_id}", headers=admin_user["headers"])
    assert detail.json()["status"] == "test"
    assert detail.json()["access_count"] == 1
    # A player outside the list still cannot see it.
    assert public_ids(db_client, user_account["headers"]) == []


def test_is_published_cannot_be_nulled(db_client, admin_user):
    campaign = create_tower(db_client, admin_user, published=True)
    response = db_client.patch(
        f"{ADMIN}/{campaign['id']}",
        json={"is_published": None},
        headers=admin_user["headers"],
    )
    assert response.status_code == 422, response.text
    detail = db_client.get(
        f"{ADMIN}/{campaign['id']}", headers=admin_user["headers"]
    )
    assert detail.json()["is_published"] is True


# ---------------------------------------------------------------------------
# Player search for the picker
# ---------------------------------------------------------------------------
def test_user_search_returns_identifiers_without_personal_data(
    db_client, admin_user, user_account
):
    response = db_client.get(
        f"{USERS_ADMIN}?search={user_account['username']}",
        headers=admin_user["headers"],
    )
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [item["id"] for item in items] == [user_account["id"]]
    assert set(items[0]) == ACCESS_USER_KEYS
    assert items[0]["username"] == user_account["username"]
    assert "email" not in items[0]

    # The email is searchable but never returned.
    by_email = db_client.get(
        f"{USERS_ADMIN}?search={user_account['email']}",
        headers=admin_user["headers"],
    )
    assert by_email.status_code == 200, by_email.text
    assert [item["id"] for item in by_email.json()["items"]] == [user_account["id"]]
    assert "email" not in by_email.json()["items"][0]

    # No match → an empty list rather than an error.
    nothing = db_client.get(
        f"{USERS_ADMIN}?search=no-such-player-{uuid.uuid4().hex[:8]}",
        headers=admin_user["headers"],
    )
    assert nothing.status_code == 200
    assert nothing.json()["items"] == []


def test_user_search_requires_admin(db_client, user_account):
    assert db_client.get(f"{USERS_ADMIN}?search=user").status_code == 401
    assert (
        db_client.get(
            f"{USERS_ADMIN}?search=user", headers=user_account["headers"]
        ).status_code
        == 403
    )
