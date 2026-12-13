from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


#: Denominators accepted by MIDI time signatures (powers of two). The client
#: uses the pair for the metronome and bar lines, so anything else would make
#: it render a meter it cannot click.
TIME_SIGNATURE_DENOMINATORS: tuple[int, ...] = (1, 2, 4, 8, 16, 32)


class SongFileResponse(BaseModel):
    """Public file metadata. Internal object-storage keys are never exposed."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    role: str
    content_type: str
    size_bytes: int
    sha256: str
    download_url: str | None = None


class SongStemsResponse(BaseModel):
    """The four optional instrumental stems of a song."""

    drums: SongFileResponse | None = None
    bass: SongFileResponse | None = None
    guitar: SongFileResponse | None = None
    others: SongFileResponse | None = None


class SongAssetsResponse(BaseModel):
    """One stable shape for the MIDI file, the stems and the instrumental."""

    midi: SongFileResponse | None = None
    stems: SongStemsResponse = Field(default_factory=SongStemsResponse)
    #: Full-mix MP3 used when ``audio_mode == "instrumental"``. Additive: an
    #: older server omits it, an older client ignores it.
    instrumental: SongFileResponse | None = None


class SongReadinessResponse(BaseModel):
    """Asset completeness for players and admins.

    ``is_playable`` only requires MIDI, so a MIDI-only song remains usable.
    ``is_complete`` / ``publish_ready`` require MIDI plus the audio selected by
    ``audio_mode``: the four stems (``stems``) or one ``instrumental`` MP3.
    """

    state: Literal["empty", "midi_only", "partial", "complete"] = "empty"
    available_roles: list[str] = Field(default_factory=list)
    missing_roles: list[str] = Field(default_factory=list)
    has_midi: bool = False
    has_all_stems: bool = False
    is_playable: bool = False
    is_complete: bool = False
    publish_ready: bool = False
    #: Audio mode the check was performed for (echo of ``songs.audio_mode``).
    audio_mode: str = "stems"


class SongSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    slug: str
    title: str
    artist: str | None
    genre: str
    bpm: int
    #: Meter of the song. Additive with a ``4`` default so cached/older
    #: payloads without the fields keep validating; ``4/4`` preserves the
    #: behaviour every song had before the meter was stored.
    time_signature_numerator: int = 4
    time_signature_denominator: int = 4
    difficulty: int
    duration_seconds: int
    cover_key: str | None
    version: int
    #: Additive: position in the Practice catalogue the client lists.
    #: ``0`` is the "unset" default of songs written outside the admin API.
    sort_order: int = 0
    description: str | None
    created_at: datetime
    #: Additive player-facing hint of the tuning the song is written for
    #: ("Standard", "Drop D", "DADGAD", ...). It never changes playback or
    #: scoring; the game fits the chart to the player's own instrument.
    recommended_tuning: str | None = None
    #: Additive: drafts are only returned to an admin that explicitly asked
    #: for them (``include_drafts=1``). Older clients ignore the field and keep
    #: seeing the published catalogue only.
    is_published: bool = True
    #: Additive: ``True`` for a published song that is restricted to its tester
    #: list. The catalogue draws a ``TEST`` badge; an older client ignores it.
    is_test: bool = False
    #: Additive: ``stems`` (four instrument tracks, the default) or
    #: ``instrumental`` (one full-mix MP3). Absence means ``stems``.
    audio_mode: str = "stems"
    #: Absolute URL of the optional full-mix preview (``role = "preview"``),
    #: or ``None`` when the song has no preview. Additive field: the catalogue
    #: and gameplay keep working without it.
    preview_url: str | None = None
    #: Optional gameplay visuals selected in the admin panel. The sheet is the
    #: character's transparent 8-pose spritesheet (4x2 grid); the background is
    #: the stage image. Both URLs are origin-relative
    #: (``/media/characters/...``, ``/media/stages/...``) and every field is
    #: ``None`` when the song has no selection, so older clients are unaffected.
    character_name: str | None = None
    character_sheet_url: str | None = None
    stage_name: str | None = None
    stage_background_url: str | None = None
    readiness: SongReadinessResponse = Field(default_factory=SongReadinessResponse)


class SongDetailResponse(SongSummaryResponse):
    files: list[SongFileResponse] = Field(default_factory=list)
    assets: SongAssetsResponse = Field(default_factory=SongAssetsResponse)
    #: Additive: absolute URL of the annotated chart (``ffchart``). ``None``
    #: when the song has no chart yet — the client then falls back to parsing
    #: the MIDI exactly as it always did. An older server omits both fields.
    chart_url: str | None = None
    #: Additive: chart revision, bumped on every editor save. Together with
    #: ``version`` it is the client's cache key for the chart document.
    chart_revision: int = 0


class SongListResponse(BaseModel):
    items: list[SongSummaryResponse]
    total: int
    limit: int
    offset: int
