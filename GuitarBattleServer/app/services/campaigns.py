"""Campaign read/write helpers shared by the public and admin API.

A campaign is a small aggregate: one row in ``campaigns`` plus an ordered list
of ``campaign_songs``. Both endpoints return the same flattened payload; the
public one filters the stages down to published songs and drops campaigns that
end up without any playable stage.

Publication is decided here, not in the endpoint:

* ``campaigns.is_published = false`` → ``draft``: invisible to every player;
* published with an empty ``campaign_access`` list → ``published``: visible to
  everyone (anonymous callers included);
* published with at least one access row → ``test``: visible only to the listed
  accounts.

An administrator bypasses the filter on every endpoint, so a draft can be
played before it is handed to testers. Nothing is cached: a flag or access
change applies to the very next request.
"""
from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, and_, delete, func, or_, select, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models.campaign import Campaign, CampaignAccess, CampaignSong
from app.models.character_unlocks import UserCampaignProgress
from app.models.song import Song
from app.models.user import User
from app.schemas.campaigns import (
    AdminCampaignAccessUser,
    AdminCampaignItem,
    CampaignItem,
    CampaignProgressItem,
    CampaignProgressResult,
    CampaignSongItem,
)
from app.schemas.gameplay_visuals import PublicCharacterResponse
from app.services.characters import grant_character, is_character_owned
from app.services.gameplay_media import character_sheet_url
from app.services.song_access import test_song_ids

#: Upper bound matching ``CampaignSongsUpdate.song_ids``; the admin UI never
#: needs more and a smaller list stays readable in one response.
MAX_CAMPAIGN_SONGS = 200

BOT_LEVEL_LABELS = {0: "easy", 1: "normal", 2: "hard"}

#: Derived publication status shown to administrators (and in the admin list).
CAMPAIGN_STATUS_DRAFT = "draft"
CAMPAIGN_STATUS_TEST = "test"
CAMPAIGN_STATUS_PUBLISHED = "published"


def campaign_status(is_published: bool, access_count: int) -> str:
    """Administrator-facing status: draft, test or published.

    The three states are mutually exclusive and fully derived from the stored
    flag plus the access list, so there is nothing to keep in sync:

    * not published → ``draft`` (the access list is irrelevant);
    * published with testers → ``test`` (only they can play it);
    * published without testers → ``published`` (everyone can play it).
    """
    if not is_published:
        return CAMPAIGN_STATUS_DRAFT
    return CAMPAIGN_STATUS_TEST if int(access_count or 0) else CAMPAIGN_STATUS_PUBLISHED


def campaign_visibility_clause(
    user: User | None,
) -> ColumnElement[bool]:
    """SQL condition selecting the campaigns ``user`` may play.

    ``user is None`` is the anonymous case: only published towers with an empty
    access list are returned, so a test tower is never leaked to a caller
    without a token. The rule is applied in SQL (not after loading), which keeps
    the query count constant and makes the list and the per-id check share
    exactly the same semantics.
    """
    if user is not None and user.is_admin:
        # The administrator previews and plays everything, flags or not.
        return true()

    has_none = ~(
        select(CampaignAccess.id)
        .where(CampaignAccess.campaign_id == Campaign.id)
        .exists()
    )
    if user is None:
        return and_(Campaign.is_published.is_(True), has_none)

    listed = (
        select(CampaignAccess.id)
        .where(
            CampaignAccess.campaign_id == Campaign.id,
            CampaignAccess.user_id == user.id,
        )
        .exists()
    )
    return and_(Campaign.is_published.is_(True), or_(has_none, listed))


def campaign_is_visible(db: Session, campaign_id: UUID, user: User | None) -> bool:
    """Same rule as :func:`campaign_visibility_clause`, checked per request."""
    return (
        db.scalar(
            select(Campaign.id).where(
                Campaign.id == campaign_id,
                campaign_visibility_clause(user),
            )
        )
        is not None
    )


def campaign_access_counts(db: Session) -> dict[UUID, int]:
    """``campaign_id -> number of testers`` in one grouped query."""
    rows = db.execute(
        select(CampaignAccess.campaign_id, func.count(CampaignAccess.id)).group_by(
            CampaignAccess.campaign_id
        )
    ).all()
    return {campaign_id: int(count) for campaign_id, count in rows}


def campaign_access_users(
    db: Session, campaign_id: UUID
) -> list[AdminCampaignAccessUser]:
    """Tester list of one tower, ordered by login.

    Only the identification fields are selected: an administrator needs to
    recognise the account, not to read its email or IP history.
    """
    rows = db.execute(
        select(User.id, User.username, User.display_name, User.avatar_image_url)
        .join(CampaignAccess, CampaignAccess.user_id == User.id)
        .where(CampaignAccess.campaign_id == campaign_id)
        .order_by(func.lower(User.username).asc(), User.id.asc())
    ).all()
    return [
        AdminCampaignAccessUser(
            id=row.id,
            username=row.username,
            display_name=row.display_name or row.username,
            avatar=row.avatar_image_url or None,
        )
        for row in rows
    ]



def effective_bot_level(campaign: Campaign, link: CampaignSong) -> int:
    """Stage level with the campaign-wide default as the fallback."""
    level = link.bot_level
    if level is None:
        level = campaign.bot_level
    return max(0, min(2, int(level)))



def campaign_query():
    """Select statement with the whole aggregate eagerly loaded."""
    return select(Campaign).options(
        selectinload(Campaign.songs).selectinload(CampaignSong.song)
    )


def get_campaign(db: Session, campaign_id: UUID) -> Campaign | None:
    return db.scalar(campaign_query().where(Campaign.id == campaign_id))


def list_campaigns(db: Session) -> Sequence[Campaign]:
    """All campaigns, stable alphabetical order (ties broken by id).

    The admin panel shows many campaigns and no pagination: the list stays
    small, and a stable order keeps the editor selection predictable.
    """
    return db.scalars(
        campaign_query().order_by(Campaign.name.asc(), Campaign.id.asc())
    ).all()


def visible_campaigns(
    db: Session, user: User | None
) -> Sequence[Campaign]:
    """Campaigns the caller may play: elite first, then the stable name order.

    The filter runs in SQL (see :func:`campaign_visibility_clause`), so a test
    tower never reaches a caller who is not on its access list — not even as an
    empty shell.

    ``is_elite`` only re-orders the result: elite towers come first and every
    other rule (publication, access list, published stages) is untouched. Within
    each group the order is the previous one — name, then id — so the listing
    stays stable and an elite flag does not reshuffle regular towers.
    """
    return db.scalars(
        campaign_query()
        .where(campaign_visibility_clause(user))
        .order_by(
            Campaign.is_elite.desc(),
            Campaign.name.asc(),
            Campaign.id.asc(),
        )
    ).all()


def serialize_campaign(
    campaign: Campaign,
    *,
    published_only: bool = False,
    admin: bool = False,
    access_count: int = 0,
    access_users: list[AdminCampaignAccessUser] | None = None,
    hidden_song_ids: Collection[UUID] = frozenset(),
    published_song_count: int = 0,
) -> CampaignItem:
    """Flatten a campaign; ``published_only`` hides unpublished stages.

    ``CampaignSongItem.bot_level`` is the *effective* stage level:
    ``campaign_songs.bot_level`` when set, otherwise the campaign default. That
    keeps old rows (``NULL``) and pre-0028 databases behaving exactly as
    before.

    The reward fields are additive. The public payload exposes the reward as the
    player-facing integer ``public_id``; the admin payload keeps the internal
    UUID (``AdminCampaignItem``). ``reward_condition`` is the administrator text
    or the derived ``"Complete <campaign name>"``. ``is_elite`` is included in
    both payloads: it is a presentation flag, not a visibility rule.

    ``access_count`` / ``access_users`` are admin-only and passed in by the
    endpoint (one grouped query for the list, one join for a single tower), so
    serializing a row never triggers an N+1 query.
    """
    songs: list[CampaignSongItem] = []
    for link in sorted(campaign.songs, key=lambda item: item.position):
        song = link.song
        if song is None:
            # The FK cascades, so this only protects against a half-deleted row.
            continue
        if published_only and (not song.is_published or song.id in hidden_song_ids):
            continue
        songs.append(
            CampaignSongItem(
                song_id=song.id,
                slug=song.slug,
                title=song.title,
                difficulty=song.difficulty,
                is_published=song.is_published,
                position=link.position,
                bot_level=effective_bot_level(campaign, link),
            )
        )

    reward = campaign.reward_character
    reward_name = reward.name if reward is not None else None
    condition: str | None = None
    if reward is not None:
        custom = (campaign.reward_condition or "").strip()
        if admin:
            # The editor round-trips the stored override only; the derived text
            # is built by the public payload and shown as the input placeholder.
            condition = custom or None
        else:
            condition = custom or f"Complete {campaign.name}"
    reward_id = None
    if reward is not None:
        reward_id = reward.id if admin else reward.public_id

    item_class = AdminCampaignItem if admin else CampaignItem
    extra = {}
    if admin:
        count = int(access_count or 0)
        extra = {
            "is_published": bool(campaign.is_published),
            "status": campaign_status(bool(campaign.is_published), count),
            "access_count": count,
            "access_users": access_users,
            # Zero means "invisible in the game": the editor warns with it.
            "published_song_count": int(published_song_count or 0),
        }
    return item_class(
        id=campaign.id,
        name=campaign.name,
        bot_level=campaign.bot_level,
        song_count=len(songs),
        songs=songs,
        reward_character_id=reward_id,
        reward_character_name=reward_name,
        reward_condition=condition,
        cover_image_url=campaign.cover_image_url or None,
        description=campaign.description or None,
        is_elite=bool(campaign.is_elite),
        created_at=campaign.created_at,
        updated_at=campaign.updated_at,
        **extra,
    )


def public_campaigns(db: Session, user: User | None = None) -> list[CampaignItem]:
    """Published view for ``user`` (``None`` = anonymous caller).

    Only published stages are included and a campaign with zero published songs
    is not a playable tower, so it is omitted. On top of that the publication
    rule applies: drafts are skipped for everyone but an administrator, and a
    test tower is returned only to the accounts on its access list. A tower that
    is not visible is skipped *before* serialization, so it cannot be inferred
    from an empty payload either.
    """
    result: list[CampaignItem] = []
    hidden = test_song_ids(db)
    for campaign in visible_campaigns(db, user):
        item = serialize_campaign(
            campaign, published_only=True, hidden_song_ids=hidden
        )
        if item.song_count:
            result.append(item)
    return result


# ---------------------------------------------------------------------------
# Tester access list (admin)
# ---------------------------------------------------------------------------
def add_campaign_access(
    db: Session, campaign: Campaign, user_ids: Sequence[UUID]
) -> None:
    """Grant access to ``user_ids``; idempotent and atomic.

    Every id is validated first, so an unknown one rejects the whole request
    with **404** and nothing is written. Ids that are already listed are
    skipped, which makes a retried request a no-op instead of a conflict. A
    concurrent duplicate insert (two administrators at the same time) is caught
    by the unique constraint and simply resolves to the stored list.
    """
    requested = list(dict.fromkeys(user_ids))
    if not requested:
        return

    found = set(
        db.scalars(select(User.id).where(User.id.in_(requested))).all()
    )
    missing = [str(user_id) for user_id in requested if user_id not in found]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Unknown user ids: " + ", ".join(missing),
        )

    existing = set(
        db.scalars(
            select(CampaignAccess.user_id).where(
                CampaignAccess.campaign_id == campaign.id,
                CampaignAccess.user_id.in_(requested),
            )
        ).all()
    )
    db.add_all(
        CampaignAccess(campaign_id=campaign.id, user_id=user_id)
        for user_id in requested
        if user_id not in existing
    )
    try:
        db.commit()
    except IntegrityError:
        # Another administrator added one of the ids in the meantime: the
        # requested state is already reached, so answer with the stored list.
        db.rollback()


def remove_campaign_access(
    db: Session, campaign: Campaign, user_id: UUID
) -> None:
    """Revoke one grant; a user who is not listed answers **404**.

    The effect is immediate: the next ``GET /campaigns`` of that account no
    longer contains the tower and every game endpoint answers 404.
    """
    row = db.scalar(
        select(CampaignAccess).where(
            CampaignAccess.campaign_id == campaign.id,
            CampaignAccess.user_id == user_id,
        )
    )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User is not in the campaign access list",
        )
    db.delete(row)
    db.commit()


def ensure_unique_name(
    db: Session, name: str, *, campaign_id: UUID | None = None
) -> None:
    """Reject a name that equals another campaign, case-insensitively."""
    normalized = name.strip().lower()
    query = select(Campaign.id).where(func.lower(Campaign.name) == normalized)
    if campaign_id is not None:
        query = query.where(Campaign.id != campaign_id)
    if db.scalar(query) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Campaign name already exists",
        )


def legacy_campaign_entries(
    campaign: Campaign, song_ids: Sequence[UUID]
) -> list[tuple[UUID, int | None]]:
    """Resolve the legacy ``song_ids`` shape to ``(song_id, bot_level)``.

    A song that is already a stage keeps its current explicit level (``NULL``
    means "campaign default", which stays ``NULL`` so a later change of the
    campaign default keeps applying). A newly added song is stored with the
    campaign default, i.e. also ``NULL``. This is why a legacy save never
    rewrites per-stage levels the administrator set earlier.
    """
    existing = {
        link.song_id: link.bot_level for link in campaign.songs
    }
    return [
        (song_id, existing.get(song_id)) for song_id in song_ids
    ]


def set_campaign_song_level(
    db: Session, campaign: Campaign, song_id: UUID, bot_level: int
) -> Campaign:
    """Change one stage's bot difficulty; the order and the list stay intact.

    Unknown ``song_id`` means the song is not a stage of this campaign → 404,
    so a typo cannot silently create a new stage.
    """
    link = db.scalar(
        select(CampaignSong).where(
            CampaignSong.campaign_id == campaign.id,
            CampaignSong.song_id == song_id,
        )
    )
    if link is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Song is not a stage of this campaign",
        )

    link.bot_level = bot_level
    campaign.updated_at = datetime.now(timezone.utc)
    db.commit()

    refreshed = get_campaign(db, campaign.id)
    assert refreshed is not None  # the row cannot disappear in this transaction
    return refreshed


def replace_campaign_songs(    db: Session,
    campaign: Campaign,
    entries: Sequence[tuple[UUID, int | None]],
) -> Campaign:
    """Replace the ordered stage list in one transaction.

    ``entries`` order becomes position 0, 1, 2… Each entry carries its
    per-stage bot level; ``None`` means "use ``campaigns.bot_level``".
    Duplicates are rejected with 422 and unknown songs with 404 before anything
    is written, so a rejected request never clears the previous list.
    """
    song_ids = [song_id for song_id, _ in entries]

    seen: set[UUID] = set()
    duplicates: list[str] = []
    for song_id in song_ids:
        if song_id in seen:
            duplicates.append(str(song_id))
        seen.add(song_id)
    if duplicates:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Duplicate song ids are not allowed: " + ", ".join(duplicates),
        )

    for _, level in entries:
        if level is not None and not 0 <= level <= 2:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="bot_level must be 0 (easy), 1 (normal) or 2 (hard)",
            )

    if song_ids:
        found = set(
            db.scalars(select(Song.id).where(Song.id.in_(list(song_ids)))).all()
        )
        missing = [str(song_id) for song_id in song_ids if song_id not in found]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Unknown song ids: " + ", ".join(missing),
            )

    # Delete first: the unique (campaign_id, position) constraint would
    # otherwise collide with the rows that are being replaced.
    db.execute(
        delete(CampaignSong).where(CampaignSong.campaign_id == campaign.id)
    )
    db.flush()
    db.add_all(
        CampaignSong(
            campaign_id=campaign.id,
            song_id=song_id,
            position=position,
            bot_level=level,
        )
        for position, (song_id, level) in enumerate(entries)
    )
    campaign.updated_at = datetime.now(timezone.utc)
    db.commit()
    # Re-select so ``songs`` and its ``song`` rows are eagerly loaded after the
    # bulk delete/re-insert; the identity-mapped campaign keeps the same id.
    refreshed = get_campaign(db, campaign.id)
    assert refreshed is not None  # the row cannot disappear in this transaction
    return refreshed


# ---------------------------------------------------------------------------
# Player progress and rewards
# ---------------------------------------------------------------------------
def public_stage_count(
    campaign: Campaign, hidden_song_ids: Collection[UUID] = frozenset()
) -> int:
    """Number of stages the client can actually play (public songs only).

    A stage whose song is unpublished, archived or a tester-only *test* song is
    not part of the public tower: it must not appear in a public stage list nor
    inflate the stage count. Callers that need several campaigns should compute
    ``test_song_ids(db)`` once and pass it in.
    """
    return sum(
        1
        for link in campaign.songs
        if link.song is not None
        and link.song.is_published
        and link.song.archived_at is None
        and link.song.id not in hidden_song_ids
    )


def displayed_stage(raw_best: int, stage_count: int) -> int:
    """Stage the player is currently on, in ``0..stage_count``.

    ``user_campaign_progress.best_stage`` is a cumulative counter: every won
    stage advances it by one, including the wins of a replayed finished tower.
    The stage of the *current* run is therefore ``best_stage % stage_count``,
    and a positive multiple of ``stage_count`` means "the run is finished".
    Every response that shows progress to a client must use this helper; the
    stored counter itself is never clamped, otherwise the modulo is destroyed
    (``min(4, 3) == 3`` would report a finished tower instead of stage 1).
    """
    if stage_count <= 0:
        return 0
    raw = int(raw_best)
    done = raw % int(stage_count)
    return int(stage_count) if (raw > 0 and done == 0) else done


def _reward_public(character) -> PublicCharacterResponse:
    return PublicCharacterResponse(
        id=character.public_id,
        name=character.name,
        sheet_url=character_sheet_url(character.sheet_key),
    )


def record_campaign_progress(
    db: Session, user, campaign: Campaign, reported_best: int
) -> CampaignProgressResult:
    """Upsert the monotonic best stage and grant the reward on completion.

    ``reported_best`` comes from the client and is therefore untrusted: it is
    clamped to the number of *published* stages before it is stored, and the
    reward is decided here from ``campaigns.reward_character_id``. A client
    cannot name a character, and replaying a completed tower never grants the
    same reward twice (``already_owned`` is reported instead).
    """
    stage_count = public_stage_count(campaign, test_song_ids(db))
    clamped = max(0, min(int(reported_best), stage_count))

    row = db.scalar(
        select(UserCampaignProgress)
        .where(
            UserCampaignProgress.user_id == user.id,
            UserCampaignProgress.campaign_id == campaign.id,
        )
        .with_for_update()
    )
    was_completed = row is not None and row.completed_at is not None

    previous_best = int(row.best_stage) if row is not None else 0
    best = max(previous_best, clamped)
    if stage_count > 0:
        # A tower that lost published stages must not report more cleared
        # stages than it can be played for.
        best = min(best, stage_count)

    completed = stage_count > 0 and best >= stage_count
    now = datetime.now(timezone.utc)

    if row is None:
        row = UserCampaignProgress(
            user_id=user.id,
            campaign_id=campaign.id,
            best_stage=best,
        )
        db.add(row)
    else:
        row.best_stage = best

    row.updated_at = now
    if completed and row.completed_at is None:
        row.completed_at = now

    unlocked: PublicCharacterResponse | None = None
    already_owned = False
    reward = campaign.reward_character
    if completed and reward is not None:
        owned_before = is_character_owned(db, user, reward)
        if not was_completed and not owned_before:
            grant_character(db, user, reward, source_campaign_id=campaign.id)
            unlocked = _reward_public(reward)
        else:
            already_owned = True

    db.commit()

    return CampaignProgressResult(
        campaign_id=campaign.id,
        # The legacy endpoint keeps storing the monotonic, clamped counter; the
        # answer uses the same "current run" view as every other endpoint.
        best_stage=displayed_stage(best, stage_count),
        stage_count=stage_count,
        completed=completed,
        unlocked_character=unlocked,
        already_owned=already_owned,
    )


def reset_campaign_progress(
    db: Session, user, campaign: Campaign
) -> CampaignProgressResult:
    """Start a new Battle run: raw ``best_stage`` drops back to ``0``.

    The client's RESET button now starts a new run on the server. Only the
    position counter is cleared; ``completed_at`` and ``completion_count`` are
    history and anti-farm data (the repeat XP factor), so they survive. No XP
    or rating is touched and the reward is never granted again. Calling this
    twice is a no-op beyond bumping ``updated_at``; no row is created for a
    player who never played the tower.
    """
    stage_count = public_stage_count(campaign, test_song_ids(db))
    row = db.scalar(
        select(UserCampaignProgress)
        .where(
            UserCampaignProgress.user_id == user.id,
            UserCampaignProgress.campaign_id == campaign.id,
        )
        .with_for_update()
    )

    completed = False
    if row is not None:
        row.best_stage = 0
        row.updated_at = datetime.now(timezone.utc)
        completed = row.completed_at is not None
        db.commit()

    return CampaignProgressResult(
        campaign_id=campaign.id,
        best_stage=0,
        stage_count=stage_count,
        completed=completed,
        unlocked_character=None,
    )


def campaign_progress_items(db: Session, user) -> list[CampaignProgressItem]:
    """Server-side progress of every campaign the player may play.

    Drafts and test towers the account is not listed for are omitted, so the
    progress list never reveals a tower the catalogue does not show. An
    administrator sees every row, like everywhere else.
    """
    rows = {
        row.campaign_id: row
        for row in db.scalars(
            select(UserCampaignProgress).where(
                UserCampaignProgress.user_id == user.id
            )
        ).all()
    }
    items: list[CampaignProgressItem] = []
    hidden = test_song_ids(db)
    for campaign in visible_campaigns(db, user):
        stage_count = public_stage_count(campaign, hidden)
        row = rows.get(campaign.id)
        # Read the raw counter WITHOUT clamping: the stage of the current run
        # is ``raw % stage_count``, so clamping first would destroy the modulo.
        best_raw = int(row.best_stage) if row is not None else 0
        completed = bool(
            (row is not None and row.completed_at is not None)
            or (stage_count > 0 and best_raw >= stage_count)
        )
        items.append(
            CampaignProgressItem(
                campaign_id=campaign.id,
                best_stage=displayed_stage(best_raw, stage_count),
                stage_count=stage_count,
                completed=completed,
            )
        )
    return items
