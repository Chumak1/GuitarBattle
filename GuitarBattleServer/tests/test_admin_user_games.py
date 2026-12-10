"""Admin statistics: one account's game history.

Covers ``GET /api/v1/admin/statistics/users/{user_id}/games`` — the endpoint
behind the «История игр» block of the account card in the statistics tab.

The rows are seeded through the ORM because the player-facing flow needs a
published song, audio readiness and a client; the endpoint itself only reads
``game_sessions`` joined with ``songs`` and ``scores``, so the seeded shape is
exactly what the real game writes today.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.models.game_session import GameSession, Score
from tests import helpers

ADMIN_STATIC = Path(__file__).resolve().parents[1] / "app" / "static" / "admin"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _history_url(user_id) -> str:
    return f"{helpers.API}/admin/statistics/users/{user_id}/games"


def _history(client, headers, user_id, **params) -> dict:
    response = client.get(_history_url(user_id), params=params, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _score(**overrides) -> dict:
    payload = {
        "score_points": 1000,
        "normalized_score": 1200,
        "accuracy_percent": 92.5,
        "max_combo": 42,
        "perfect_count": 30,
        "good_count": 5,
        "miss_count": 2,
        "completion_percent": 96.0,
        "avg_timing_error_ms": 12.5,
        "notes_total": 100,
        "notes_played": 96,
    }
    payload.update(overrides)
    return payload


def _seed_attempt(
    db_session,
    *,
    user_id,
    song_id,
    started_at: datetime,
    finished_at: datetime | None = None,
    mode: str = "normal",
    speed_percent: int = 100,
    score: dict | None = None,
) -> GameSession:
    """One ``game_sessions`` row, with its ``scores`` row when it finished."""
    session = GameSession(
        user_id=uuid.UUID(user_id),
        song_id=uuid.UUID(song_id),
        song_version=1,
        speed_percent=speed_percent,
        mode=mode,
        started_at=started_at,
        finished_at=finished_at,
        status="finished" if finished_at is not None else "started",
    )
    db_session.add(session)
    db_session.flush()
    if score is not None:
        db_session.add(Score(session_id=session.id, **score))
    db_session.commit()
    return session


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
def test_history_requires_admin(db_client, admin_user, user_account):
    response = db_client.get(_history_url(user_account["id"]))
    assert response.status_code == 401

    response = db_client.get(
        _history_url(user_account["id"]), headers=user_account["headers"]
    )
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# Shape
# ---------------------------------------------------------------------------
def test_history_item_shape(db_client, db_session, admin_user, published_song):
    player = helpers.register_user(db_client)
    started = _now() - timedelta(hours=2)
    session = _seed_attempt(
        db_session,
        user_id=player["id"],
        song_id=published_song["id"],
        started_at=started,
        finished_at=started + timedelta(seconds=90),
        score=_score(),
    )

    data = _history(db_client, admin_user["headers"], player["id"])

    assert data["user_id"] == player["id"]
    assert data["total"] == 1
    assert data["limit"] == 20
    assert data["offset"] == 0
    assert len(data["items"]) == 1

    item = data["items"][0]
    assert item["session_id"] == str(session.id)
    assert item["mode"] == "normal"
    assert item["speed_percent"] == 100
    assert item["status"] == "finished"
    assert item["finished_at"] is not None
    assert item["duration_seconds"] == 90

    # The song is joined, so the panel never needs a second request.
    assert item["song_id"] == published_song["id"]
    assert item["song_slug"] == published_song["slug"]
    assert item["song_title"] == published_song["title"]
    assert item["song_artist"] == published_song["artist"]
    assert item["song_difficulty"] == published_song["difficulty"]
    assert item["song_archived"] is False

    score = item["score"]
    assert score["score_points"] == 1000
    assert score["normalized_score"] == 1200
    assert score["accuracy"] == pytest.approx(92.5)
    assert score["max_combo"] == 42
    assert score["perfect"] == 30
    assert score["good"] == 5
    assert score["miss"] == 2
    assert score["completion"] == pytest.approx(96.0)
    assert score["avg_timing_error_ms"] == pytest.approx(12.5)
    assert score["notes_total"] == 100
    assert score["notes_played"] == 96
    assert score["created_at"] is not None

    # Personal data stays in GET /admin/statistics/users.
    assert "email" not in item
    assert "username" not in item
    assert "registration_ip" not in item
    assert player["email"] not in str(data)


# ---------------------------------------------------------------------------
# Isolation, ordering and paging
# ---------------------------------------------------------------------------
def test_history_is_scoped_to_one_account(
    db_client, db_session, admin_user, published_song
):
    alice = helpers.register_user(db_client, username=helpers.unique("alice"))
    bob = helpers.register_user(db_client, username=helpers.unique("bob"))
    started = _now() - timedelta(hours=1)
    alice_session = _seed_attempt(
        db_session,
        user_id=alice["id"],
        song_id=published_song["id"],
        started_at=started,
        finished_at=started + timedelta(seconds=60),
        score=_score(score_points=111),
    )
    _seed_attempt(
        db_session,
        user_id=bob["id"],
        song_id=published_song["id"],
        started_at=started,
        finished_at=started + timedelta(seconds=60),
        score=_score(score_points=999),
    )

    data = _history(db_client, admin_user["headers"], alice["id"])
    assert data["total"] == 1
    assert [item["session_id"] for item in data["items"]] == [str(alice_session.id)]
    assert data["items"][0]["score"]["score_points"] == 111

    bob_data = _history(db_client, admin_user["headers"], bob["id"])
    assert bob_data["total"] == 1
    assert bob_data["items"][0]["score"]["score_points"] == 999


def test_history_is_newest_first_and_paginated(
    db_client, db_session, admin_user, published_song
):
    player = helpers.register_user(db_client)
    now = _now()
    sessions = []
    # Oldest first in the loop, so the expected order is the reverse.
    for index, minutes in enumerate((50, 40, 30, 20, 10)):
        started = now - timedelta(minutes=minutes)
        sessions.append(
            _seed_attempt(
                db_session,
                user_id=player["id"],
                song_id=published_song["id"],
                started_at=started,
                finished_at=started + timedelta(seconds=30),
                score=_score(score_points=100 * (index + 1)),
            )
        )

    first_page = _history(db_client, admin_user["headers"], player["id"], limit=2)
    assert first_page["total"] == 5
    assert first_page["limit"] == 2
    assert [item["score"]["score_points"] for item in first_page["items"]] == [500, 400]

    second_page = _history(
        db_client, admin_user["headers"], player["id"], limit=2, offset=2
    )
    assert [item["score"]["score_points"] for item in second_page["items"]] == [300, 200]
    assert second_page["total"] == 5

    last_page = _history(
        db_client, admin_user["headers"], player["id"], limit=2, offset=4
    )
    assert [item["score"]["score_points"] for item in last_page["items"]] == [100]

    beyond = _history(
        db_client, admin_user["headers"], player["id"], limit=2, offset=10
    )
    assert beyond["items"] == []
    # ``total`` always counts every filtered row, not just the current page.
    assert beyond["total"] == 5

    # Newest first really is the newest session, not just its score.
    assert first_page["items"][0]["session_id"] == str(sessions[-1].id)
    assert last_page["items"][0]["session_id"] == str(sessions[0].id)

    response = db_client.get(
        _history_url(player["id"]),
        params={"limit": 101},
        headers=admin_user["headers"],
    )
    assert response.status_code == 422


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------
def test_history_mode_filter(db_client, db_session, admin_user, published_song):
    player = helpers.register_user(db_client)
    now = _now()
    for index, mode in enumerate(("normal", "daily", "practice", "preview")):
        started = now - timedelta(minutes=40 - index)
        _seed_attempt(
            db_session,
            user_id=player["id"],
            song_id=published_song["id"],
            started_at=started,
            finished_at=started + timedelta(seconds=20),
            mode=mode,
            score=_score(score_points=10 + index),
        )

    everything = _history(db_client, admin_user["headers"], player["id"])
    assert everything["total"] == 4

    practice = _history(db_client, admin_user["headers"], player["id"], mode="practice")
    assert practice["total"] == 1
    assert practice["items"][0]["mode"] == "practice"

    daily = _history(db_client, admin_user["headers"], player["id"], mode="daily")
    assert daily["total"] == 1
    assert daily["items"][0]["score"]["score_points"] == 11

    # An unknown mode is a validation error, not a silently empty history.
    response = db_client.get(
        _history_url(player["id"]),
        params={"mode": "online"},
        headers=admin_user["headers"],
    )
    assert response.status_code == 422


# ---------------------------------------------------------------------------
# Unfinished attempts
# ---------------------------------------------------------------------------
def test_unfinished_session_has_no_score(
    db_client, db_session, admin_user, published_song
):
    player = helpers.register_user(db_client)
    started = _now() - timedelta(minutes=5)
    session = _seed_attempt(
        db_session,
        user_id=player["id"],
        song_id=published_song["id"],
        started_at=started,
        mode="daily",
        speed_percent=80,
    )

    data = _history(db_client, admin_user["headers"], player["id"])
    assert data["total"] == 1
    item = data["items"][0]
    assert item["session_id"] == str(session.id)
    assert item["status"] == "started"
    assert item["finished_at"] is None
    assert item["duration_seconds"] is None
    assert item["score"] is None
    # The attempt itself is still described.
    assert item["mode"] == "daily"
    assert item["speed_percent"] == 80
    assert item["song_title"] == published_song["title"]


# ---------------------------------------------------------------------------
# Archived songs
# ---------------------------------------------------------------------------
def test_archived_song_keeps_its_history(
    db_client, db_session, admin_user, published_song
):
    player = helpers.register_user(db_client)
    started = _now() - timedelta(hours=3)
    _seed_attempt(
        db_session,
        user_id=player["id"],
        song_id=published_song["id"],
        started_at=started,
        finished_at=started + timedelta(seconds=120),
        score=_score(score_points=777),
    )

    response = db_client.post(
        f"{helpers.API}/admin/songs/{published_song['id']}/archive",
        headers=admin_user["headers"],
    )
    assert response.status_code == 200, response.text

    data = _history(db_client, admin_user["headers"], player["id"])
    assert data["total"] == 1
    item = data["items"][0]
    assert item["song_id"] == published_song["id"]
    assert item["song_title"] == published_song["title"]
    assert item["song_slug"] == published_song["slug"]
    assert item["song_archived"] is True
    assert item["score"]["score_points"] == 777


# ---------------------------------------------------------------------------
# Empty history, unknown account, exclusion flag
# ---------------------------------------------------------------------------
def test_empty_history(db_client, admin_user):
    player = helpers.register_user(db_client)

    data = _history(db_client, admin_user["headers"], player["id"])
    assert data["items"] == []
    assert data["total"] == 0


def test_unknown_user_is_404(db_client, admin_user):
    response = db_client.get(
        _history_url(uuid.uuid4()), headers=admin_user["headers"]
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "user_not_found"


def test_history_ignores_the_statistics_exclusion_flag(
    db_client, db_session, admin_user, published_song
):
    """The flag only hides an account from the aggregates, never its own card."""
    player = helpers.register_user(db_client)
    started = _now() - timedelta(hours=4)
    _seed_attempt(
        db_session,
        user_id=player["id"],
        song_id=published_song["id"],
        started_at=started,
        finished_at=started + timedelta(seconds=45),
        score=_score(score_points=321),
    )

    response = db_client.patch(
        f"{helpers.API}/admin/statistics/users/{player['id']}",
        json={"statistics_excluded": True},
        headers=admin_user["headers"],
    )
    assert response.status_code == 200, response.text
    assert response.json()["statistics_excluded"] is True

    data = _history(db_client, admin_user["headers"], player["id"])
    assert data["total"] == 1
    assert data["items"][0]["score"]["score_points"] == 321


# ---------------------------------------------------------------------------
# Admin page wiring
# ---------------------------------------------------------------------------
def test_account_card_renders_the_games_history():
    script = (ADMIN_STATIC / "admin-statistics.js").read_text(encoding="utf-8")
    # The block, its mode filter and its pager live in the account card.
    assert "История игр" in script
    assert "statsUserGamesMode" in script
    assert "statsUserGamesPrev" in script
    assert "statsUserGamesNext" in script
    assert "/admin/statistics/users/" in script
    assert "/games?" in script
    # An empty result and an unfinished attempt both have an explicit state.
    assert "Игр пока нет." in script
    assert "не завершена" in script
