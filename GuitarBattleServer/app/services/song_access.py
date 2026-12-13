"""Song publication visibility and the per-song tester access list.

The rules mirror ``app.services.campaigns`` one-for-one, so an administrator
learns a single model for towers and songs:

* ``songs.is_published = false`` -> ``draft``: invisible to every player;
* published with an empty ``song_access`` list -> ``published``: visible to
  everyone (anonymous callers included);
* published with at least one access row -> ``test``: visible only to the
  listed accounts.

An administrator bypasses the filter on every endpoint, so a draft can be
previewed before it is handed to testers. Nothing is cached: a flag or access
change applies to the very next request.

``public_song_clause()`` is the reusable "this song is part of the public
catalogue" SQL condition (published **and** without testers). Every aggregate,
leaderboard, tower stage list and duel song picker that means *public* uses it,
so a test song never leaks through a ranking or another feature. Catalogue,
detail and file download use :func:`song_visibility_clause`, which additionally
lets a listed tester through.
"""
from __future__ import annotations

from collections.abc import Collection, Sequence
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, and_, func, or_, select, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.song import Song, SongAccess
from app.models.user import User
from app.schemas.admin_songs import AdminSongAccessUser

#: Derived publication status shown to administrators.
SONG_STATUS_DRAFT = "draft"
SONG_STATUS_TEST = "test"
SONG_STATUS_PUBLISHED = "published"


def song_status(is_published: bool, access_count: int) -> str:
    """Administrator-facing status: draft, test or published.

    The three states are mutually exclusive and fully derived from the stored
    flag plus the access list, so there is nothing to keep in sync:

    * not published -> ``draft`` (the access list is irrelevant);
    * published with testers -> ``test`` (only they can see it);
    * published without testers -> ``published`` (everyone can see it).
    """
    if not is_published:
        return SONG_STATUS_DRAFT
    return SONG_STATUS_TEST if int(access_count or 0) else SONG_STATUS_PUBLISHED


def _has_no_testers() -> ColumnElement[bool]:
    return ~(
        select(SongAccess.id)
        .where(SongAccess.song_id == Song.id)
        .exists()
    )


def not_test_song_clause() -> ColumnElement[bool]:
    """Song without any tester row, published or not.

    Use this to keep a *test* song out of an aggregate that must keep counting
    unpublished/archived songs (for example the legacy rating of results a
    player already earned). For "public catalogue only" use
    :func:`public_song_clause`.
    """
    return _has_no_testers()


def _is_listed(user: User) -> ColumnElement[bool]:
    return (
        select(SongAccess.id)
        .where(
            SongAccess.song_id == Song.id,
            SongAccess.user_id == user.id,
        )
        .exists()
    )


def public_song_clause() -> ColumnElement[bool]:
    """Published song without testers: the only kind a public query may see.

    Use this wherever "public" is meant - leaderboards, statistics, tower stage
    lists, daily scheduling, duel song pickers. It never depends on the caller,
    so old results of an unpublished or test song cannot re-enter a public
    aggregate.
    """
    return and_(Song.is_published.is_(True), _has_no_testers())


def _published_or_listed_clause(user: User | None) -> ColumnElement[bool]:
    """Published **and** (no testers or listed for ``user``).

    The player rule, applied to every caller: a draft never matches, because
    ``Song.is_published`` is required. An administrator gets exactly the same
    catalogue as a tester of the same account, which is what makes a test song
    appear in the Practice list of an administrator who is on its access list.
    """
    if user is not None:
        return and_(
            Song.is_published.is_(True),
            or_(_has_no_testers(), _is_listed(user)),
        )
    return public_song_clause()


def song_visibility_clause(user: User | None) -> ColumnElement[bool]:
    """SQL condition selecting the songs ``user`` may read (detail/download).

    Semantics:

    * administrator -> everything (every song read is an admin action, so a
      draft can be opened by id for preview);
    * anonymous -> published without testers;
    * signed-in player -> published and (no testers or listed for them).

    The *catalogue* is stricter: see :func:`song_catalogue_clause`, where an
    administrator without ``include_drafts`` gets the player rule instead, so
    the token the desktop client now always sends cannot start leaking drafts.
    """
    if user is not None and user.is_admin:
        return true()
    return _published_or_listed_clause(user)


def song_catalogue_clause(
    user: User | None, *, include_drafts: bool = False
) -> ColumnElement[bool]:
    """Visibility of the *list* endpoint.

    ``include_drafts`` is the administrator's explicit preview: everything,
    drafts included. Without it every caller — administrators too — gets the
    player rule (published and (no testers or listed)), so:

    * a draft stays out of the catalogue (``Song.is_published`` is required);
    * a published *test* song is listed for the accounts in ``song_access``,
      administrators included. A test song follows the same logic as a test
      tower: being listed is what makes it visible, not the admin flag.
    """
    if user is not None and user.is_admin and include_drafts:
        return true()
    return _published_or_listed_clause(user)


def song_is_visible(db: Session, song: Song, user: User | None) -> bool:
    """Same rule as :func:`song_visibility_clause`, checked per row.

    A missing row and a hidden row are deliberately indistinguishable: the
    endpoints answer 404 for both.
    """
    if user is not None and user.is_admin:
        return True
    if not song.is_published:
        return False
    testers = db.scalar(
        select(func.count(SongAccess.id)).where(SongAccess.song_id == song.id)
    )
    if not int(testers or 0):
        return True
    return user is not None and (
        db.scalar(
            select(SongAccess.id).where(
                SongAccess.song_id == song.id,
                SongAccess.user_id == user.id,
            )
        )
        is not None
    )


def song_is_public(db: Session, song: Song) -> bool:
    """Published and without testers: the song is in the public catalogue."""
    if not song.is_published:
        return False
    return song_access_counts(db, [song.id]).get(song.id, 0) == 0


def require_visible_song(db: Session, song: Song | None, user: User | None) -> Song:
    """404 for a missing, archived or hidden song (never 403)."""
    if song is None or song.archived_at is not None or not song_is_visible(db, song, user):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Song not found"
        )
    return song


def test_song_ids(db: Session) -> set[UUID]:
    """Ids of songs that have at least one tester row (one query per request)."""
    return set(db.scalars(select(SongAccess.song_id).distinct()).all())


def song_access_counts(
    db: Session, song_ids: Collection[UUID] | None = None
) -> dict[UUID, int]:
    """``song_id -> number of testers`` in one grouped query.

    ``song_ids`` narrows the answer for a single row; without it the whole
    table is grouped, which is what the admin list needs.
    """
    stmt = select(SongAccess.song_id, func.count(SongAccess.id)).group_by(
        SongAccess.song_id
    )
    if song_ids is not None:
        ids = list(song_ids)
        if not ids:
            return {}
        stmt = stmt.where(SongAccess.song_id.in_(ids))
    rows = db.execute(stmt).all()
    return {song_id: int(count) for song_id, count in rows}


def song_access_users(db: Session, song_id: UUID) -> list[AdminSongAccessUser]:
    """Tester list of one song, ordered by login.

    Only identification fields are selected: an administrator needs to
    recognise the account, not to read its email or IP history.
    """
    rows = db.execute(
        select(User.id, User.username, User.display_name, User.avatar_image_url)
        .join(SongAccess, SongAccess.user_id == User.id)
        .where(SongAccess.song_id == song_id)
        .order_by(func.lower(User.username).asc(), User.id.asc())
    ).all()
    return [
        AdminSongAccessUser(
            id=row.id,
            username=row.username,
            display_name=row.display_name or row.username,
            avatar=row.avatar_image_url or None,
        )
        for row in rows
    ]


def add_song_access(db: Session, song: Song, user_ids: Sequence[UUID]) -> None:
    """Grant access to ``user_ids``; idempotent and atomic.

    Every id is validated first, so an unknown one rejects the whole request
    with **404** and nothing is written. Ids that are already listed are
    skipped, which makes a retried request a no-op instead of a conflict.
    """
    requested = list(dict.fromkeys(user_ids))
    if not requested:
        return

    found = set(db.scalars(select(User.id).where(User.id.in_(requested))).all())
    missing = [str(user_id) for user_id in requested if user_id not in found]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Unknown user ids: " + ", ".join(missing),
        )

    existing = set(
        db.scalars(
            select(SongAccess.user_id).where(
                SongAccess.song_id == song.id,
                SongAccess.user_id.in_(requested),
            )
        ).all()
    )
    db.add_all(
        SongAccess(song_id=song.id, user_id=user_id)
        for user_id in requested
        if user_id not in existing
    )
    try:
        db.commit()
    except IntegrityError:
        # Another administrator added one of the ids in the meantime: the
        # requested state is already reached, so answer with the stored list.
        db.rollback()


def remove_song_access(db: Session, song: Song, user_id: UUID) -> None:
    """Revoke one grant; a user who is not listed answers **404**.

    The effect is immediate: the next catalogue request of that account no
    longer contains the song and every song endpoint answers 404.
    """
    row = db.scalar(
        select(SongAccess).where(
            SongAccess.song_id == song.id,
            SongAccess.user_id == user_id,
        )
    )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User is not in the song access list",
        )
    db.delete(row)
    db.commit()
