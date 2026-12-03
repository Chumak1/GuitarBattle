"""Campaign "elite" flag (migration 0039).

Product rules pinned here:

* ``campaigns.is_elite`` defaults to ``false`` and is part of both the public
  and the admin payload (an additive field: an older client ignores it);
* the public ``GET /campaigns`` lists elite towers first, keeping the previous
  stable order (name, then id) inside the elite and the regular group;
* the administrator can set/clear the flag on create and with ``PATCH``;
* elitism never bypasses the visibility rules: a draft elite tower stays
  hidden and a test elite tower stays restricted to its access list.
"""
from __future__ import annotations

from tests import helpers

API = helpers.API
ADMIN = f"{API}/admin/campaigns"
PUBLIC = f"{API}/campaigns"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def create_tower(
    client,
    admin_user,
    *,
    name: str,
    elite: bool | None = None,
    published: bool = True,
) -> dict:
    """Create a one-stage tower; ``elite=None`` omits the field entirely.

    The stage is a published song, so the only reason a tower can be missing
    from ``GET /campaigns`` is the visibility rule being tested.
    """
    payload = {
        "name": name,
        "bot_level": 1,
        "is_published": published,
    }
    if elite is not None:
        payload["is_elite"] = elite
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


def public_towers(client, headers: dict | None = None) -> list[dict]:
    response = client.get(PUBLIC, headers=headers or {})
    assert response.status_code == 200, response.text
    return response.json()["items"]


def public_ids(client, headers: dict | None = None) -> list[str]:
    return [item["id"] for item in public_towers(client, headers)]


def add_access(client, admin_user, campaign_id: str, user_ids: list[str]):
    return client.post(
        f"{ADMIN}/{campaign_id}/access",
        json={"user_ids": user_ids},
        headers=admin_user["headers"],
    )


# ---------------------------------------------------------------------------
# Default and payload
# ---------------------------------------------------------------------------
def test_is_elite_defaults_to_false_and_is_public(db_client, admin_user):
    campaign = create_tower(db_client, admin_user, name="Regular tower")
    assert campaign["is_elite"] is False

    # The admin detail and the collection both carry the stored value.
    detail = db_client.get(f"{ADMIN}/{campaign['id']}", headers=admin_user["headers"])
    assert detail.status_code == 200, detail.text
    assert detail.json()["is_elite"] is False
    listed = db_client.get(ADMIN, headers=admin_user["headers"]).json()["items"]
    assert listed[0]["is_elite"] is False

    # The public payload exposes the additive field too.
    items = public_towers(db_client)
    assert [item["id"] for item in items] == [campaign["id"]]
    assert items[0]["is_elite"] is False


def test_admin_can_set_and_clear_the_elite_flag(db_client, admin_user):
    campaign = create_tower(db_client, admin_user, name="Switch tower")
    url = f"{ADMIN}/{campaign['id']}"

    enabled = db_client.patch(
        url, json={"is_elite": True}, headers=admin_user["headers"]
    )
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["is_elite"] is True
    # An independent flag: publication is untouched by the elite update.
    assert enabled.json()["is_published"] is True
    assert public_towers(db_client)[0]["is_elite"] is True

    disabled = db_client.patch(
        url, json={"is_elite": False}, headers=admin_user["headers"]
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["is_elite"] is False
    assert public_towers(db_client)[0]["is_elite"] is False

    # ``is_elite`` is NOT NULL, exactly like ``is_published``: no silent reset.
    rejected = db_client.patch(
        url, json={"is_elite": None}, headers=admin_user["headers"]
    )
    assert rejected.status_code == 422, rejected.text
    detail = db_client.get(url, headers=admin_user["headers"])
    assert detail.json()["is_elite"] is False

    # A tower can be created as elite right away.
    created = create_tower(
        db_client, admin_user, name="Born elite", elite=True
    )
    assert created["is_elite"] is True


# ---------------------------------------------------------------------------
# Ordering
# ---------------------------------------------------------------------------
def test_elite_towers_come_first_with_a_stable_inner_order(db_client, admin_user):
    # Created out of alphabetical order on purpose: the response must depend on
    # name, not on insertion order.
    gamma = create_tower(db_client, admin_user, name="Gamma regular")
    elite_zulu = create_tower(
        db_client, admin_user, name="Elite Zulu", elite=True
    )
    alpha = create_tower(db_client, admin_user, name="Alpha regular")
    elite_omega = create_tower(
        db_client, admin_user, name="Elite Omega", elite=True
    )

    expected = [
        elite_omega["id"],
        elite_zulu["id"],
        # The regular group keeps the pre-0039 order (name, then id).
        alpha["id"],
        gamma["id"],
    ]
    assert public_ids(db_client) == expected
    # Repeat requests are stable.
    assert public_ids(db_client) == expected
    assert [item["is_elite"] for item in public_towers(db_client)] == [
        True,
        True,
        False,
        False,
    ]


# ---------------------------------------------------------------------------
# Visibility is unchanged by the flag
# ---------------------------------------------------------------------------
def test_draft_elite_tower_stays_hidden(db_client, admin_user, user_account):
    campaign = create_tower(
        db_client, admin_user, name="Draft elite", elite=True, published=False
    )
    assert campaign["is_elite"] is True
    assert campaign["is_published"] is False

    assert public_ids(db_client) == []
    assert public_ids(db_client, user_account["headers"]) == []
    # The administrator still previews it (admin bypass is independent).
    assert public_ids(db_client, admin_user["headers"]) == [campaign["id"]]

    # Publishing it makes it public for everyone — elite does not restrict.
    published = helpers.publish_campaign(
        db_client, admin_user["headers"], campaign["id"]
    )
    assert published["is_elite"] is True
    assert public_ids(db_client) == [campaign["id"]]
    assert public_ids(db_client, user_account["headers"]) == [campaign["id"]]


def test_elite_test_tower_stays_restricted_to_its_access_list(
    db_client, admin_user, user_account, second_user
):
    campaign = create_tower(
        db_client, admin_user, name="Elite test", elite=True, published=True
    )
    campaign_id = campaign["id"]

    granted = add_access(db_client, admin_user, campaign_id, [user_account["id"]])
    assert granted.status_code == 200, granted.text
    assert granted.json()["is_elite"] is True
    assert granted.json()["status"] == "test"

    assert public_ids(db_client, user_account["headers"]) == [campaign_id]
    assert public_ids(db_client) == []
    assert public_ids(db_client, second_user["headers"]) == []

    # The game endpoints still answer 404 for an outsider.
    denied = db_client.post(
        f"{PUBLIC}/{campaign_id}/progress",
        json={"best_stage": 1},
        headers=second_user["headers"],
    )
    assert denied.status_code == 404, denied.text


def test_admin_list_keeps_the_existing_order_independent_of_elite(
    db_client, admin_user
):
    """The editor list stays alphabetical so the selection is predictable."""
    create_tower(db_client, admin_user, name="Alpha regular")
    create_tower(db_client, admin_user, name="Zulu elite", elite=True)

    names = [
        item["name"]
        for item in db_client.get(ADMIN, headers=admin_user["headers"]).json()["items"]
    ]
    assert names == ["Alpha regular", "Zulu elite"]
