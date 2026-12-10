"""Request/response models for activity telemetry and admin statistics."""
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class HeartbeatRequest(BaseModel):
    client_session_id: str = Field(min_length=1, max_length=64)
    # Telemetry must never be rejected for a cosmetic reason: version, platform
    # and mode are trimmed and truncated to the column width instead of failing
    # the whole heartbeat (a rejected heartbeat would lose app time).
    app_version: str | None = None
    platform: str | None = None
    final: bool = False

    @field_validator("client_session_id")
    @classmethod
    def trim_client_session_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("client_session_id must not be blank")
        return cleaned

    @field_validator("app_version", "platform")
    @classmethod
    def trim_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned[:32] or None


class HeartbeatResponse(BaseModel):
    session_id: UUID
    started_at: datetime
    last_seen_at: datetime


class GameLaunchRequest(BaseModel):
    client_session_id: str | None = Field(default=None, max_length=64)
    game_key: str = Field(min_length=1)
    song_id: UUID | None = None
    mode: str | None = None

    @field_validator("game_key")
    @classmethod
    def trim_game_key(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("game_key must not be blank")
        # Keys such as ``local:<slug>`` can exceed the column width; keep the
        # launch instead of dropping it.
        return cleaned[:120]

    @field_validator("client_session_id")
    @classmethod
    def trim_client_session_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned[:64] or None

    @field_validator("mode")
    @classmethod
    def trim_mode(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned[:32] or None


class GameLaunchResponse(BaseModel):
    id: UUID


class StatisticsCountryItem(BaseModel):
    """One country of registration in the overview top list."""

    code: str
    name: str | None = None
    users: int


class StatisticsOverview(BaseModel):
    generated_at: datetime
    users_total: int
    users_active_24h: int
    users_active_7d: int
    sessions_total: int
    app_seconds_total: int
    avg_session_seconds: int
    launches_total: int
    launches_24h: int
    # Additive: the ten countries with the most accounts, most players first.
    # Empty for a database that has no resolved countries yet.
    countries: list[StatisticsCountryItem] = Field(default_factory=list)


class UserPlatform(BaseModel):
    """One distinct OS name a user's client reported, newest first.

    ``name`` is the raw ``juce::SystemStats::getOperatingSystemName()`` string
    (``Windows 11``, ``Mac OSX 26.1``), ``family`` is the normalized value for
    display (``Windows``, ``macOS``, ``Linux``, ``Unknown``).
    """

    name: str
    family: str
    last_seen_at: datetime
    sessions: int


class StatisticsUserItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: UUID
    username: str
    display_name: str
    email: str
    is_active: bool
    created_at: datetime
    app_seconds_total: int
    sessions_count: int
    last_seen_at: datetime | None
    launches_count: int
    last_launch_at: datetime | None
    games_distinct: int
    # Game results are stored in ``scores`` and linked through ``game_sessions``.
    scores_count: int
    best_score: int | None
    # Server-authoritative progression.
    level: int
    xp_total: int
    # Distinct OS names seen in the user's app sessions, sorted by the newest
    # heartbeat first. Empty for accounts that never reported a platform, so
    # older admin clients that ignore the field keep working.
    platforms: list[UserPlatform] = Field(default_factory=list)
    last_platform: str | None = None
    # Country of registration (additive). Resolved server-side from the IP the
    # account was created with; NULL for accounts created before migration
    # 0019, so the admin panel renders "—". ``country_flag`` is the emoji for
    # ``country_code``, computed here so every admin client shows the same
    # thing.
    country_code: str | None = None
    country_name: str | None = None
    country_flag: str | None = None
    # The public addresses the account was registered from and last signed in
    # from. Shown in the admin tooltip only.
    registration_ip: str | None = None
    last_login_ip: str | None = None
    # Compact game-mode summaries (additive). Both groups are filled by one
    # grouped query for the users on the current page:
    # * ``online_*`` — finished *online* human duels only, rating is the newest
    #   non-NULL one (``null`` when the player was never rated);
    # * ``battle_*`` — completed towers and cleared stages, with the stage count
    #   clamped to the published stages of each tower.
    online_rating: int | None = None
    online_matches: int = 0
    online_wins: int = 0
    online_losses: int = 0
    battle_towers_completed: int = 0
    battle_stages_cleared: int = 0
    # ``True`` when the account is left out of the overview and per-game
    # counters (friends, admin and test accounts). The row is still listed here
    # so the flag can be switched back off.
    statistics_excluded: bool = False


class StatisticsUserList(BaseModel):
    items: list[StatisticsUserItem]
    total: int
    limit: int
    offset: int


class StatisticsUserExclusionUpdate(BaseModel):
    """Body of ``PATCH /admin/statistics/users/{user_id}``.

    ``true`` excludes the account from every statistics aggregate, ``false``
    counts it again. Sending the current value is an idempotent no-op.
    """

    statistics_excluded: bool = Field(
        description="True keeps the account out of the internal statistics"
    )


class StatisticsUserExclusion(BaseModel):
    """The flag as stored after a successful update."""

    user_id: UUID
    statistics_excluded: bool


class StatisticsGameItem(BaseModel):
    game_key: str
    title: str
    launches: int
    unique_users: int
    last_launch_at: datetime | None


class StatisticsGameList(BaseModel):
    items: list[StatisticsGameItem]
    total: int


class StatisticsUserGameScore(BaseModel):
    """Result of one finished attempt, straight from its ``scores`` row.

    Nothing is recomputed: the panel shows the same numbers the player's
    profile and the leaderboard are built from. ``normalized_score`` stays
    ``NULL`` for unranked attempts (preview, practice, test songs) and for rows
    written before migration 0030, exactly like the player-facing endpoints.
    """

    score_points: int
    normalized_score: int | None = None
    accuracy: float
    max_combo: int
    perfect: int
    good: int
    miss: int
    completion: float
    avg_timing_error_ms: float | None = None
    notes_total: int | None = None
    notes_played: int | None = None
    created_at: datetime


class StatisticsUserGameItem(BaseModel):
    """One attempt of one account, newest first in
    :class:`StatisticsUserGameList`.

    An attempt that was started but never finished has no score: ``score`` is
    ``None``, ``finished_at``/``duration_seconds`` are ``None`` and the mode,
    speed and status fields still describe it. The song columns are nullable
    only for defence in depth (``game_sessions.song_id`` is ``ON DELETE
    RESTRICT``); an archived song keeps its row and therefore still renders
    its title, with ``song_archived = True``.
    """

    session_id: UUID
    started_at: datetime
    finished_at: datetime | None = None
    #: ``finished_at - started_at`` in whole seconds, clamped at zero.
    #: ``NULL`` while the attempt is unfinished, never ``0`` for a real run.
    duration_seconds: int | None = None
    #: ``normal``, ``daily``, ``preview`` or ``practice`` (see ``game_sessions``).
    mode: str
    speed_percent: int
    status: str
    song_id: UUID | None = None
    song_slug: str | None = None
    song_title: str | None = None
    song_artist: str | None = None
    song_difficulty: int | None = None
    song_archived: bool = False
    score: StatisticsUserGameScore | None = None


class StatisticsUserGameList(BaseModel):
    """One page of an account's game history."""

    user_id: UUID
    items: list[StatisticsUserGameItem]
    total: int
    limit: int
    offset: int
