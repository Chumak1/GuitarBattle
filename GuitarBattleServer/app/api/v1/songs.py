from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.auth import get_song_read_user
from app.config import settings
from app.database import get_db
from app.models.song import Song, SongFile
from app.models.song_chart import SongChart
from app.models.user import User
from app.schemas.song_chart import ChartDocument
from app.schemas.songs import (
    SongAssetsResponse,
    SongDetailResponse,
    SongFileResponse,
    SongListResponse,
    SongStemsResponse,
    SongSummaryResponse,
)
from app.services.song_access import (
    song_access_counts,
    song_catalogue_clause,
    song_is_visible,
)
from app.services.song_chart import repair_stored_midi_chart
from app.services.song_order import SONG_ORDER
from app.services.song_assets import (
    ASSET_ROLES,
    PREVIEW_ROLE,
    PUBLIC_DOWNLOAD_ROLES,
    build_readiness,
    load_active_files_by_song,
)
from app.services.gameplay_media import character_sheet_url, stage_background_url

router = APIRouter(prefix="/songs", tags=["songs"])


def _public_file_response(song: Song, stored_file: SongFile) -> SongFileResponse:
    return SongFileResponse(
        id=stored_file.id,
        role=stored_file.role,
        content_type=stored_file.content_type,
        size_bytes=stored_file.size_bytes,
        sha256=stored_file.sha256,
        download_url=(
            f"{settings.api_v1_prefix}/songs/{song.slug}/files/{stored_file.id}/download"
            if stored_file.role in PUBLIC_DOWNLOAD_ROLES
            else None
        ),
    )


def _preview_url(
    request: Request, song: Song, files_by_role: dict[str, SongFile]
) -> str | None:
    """Absolute URL of the active preview, or ``None`` when it is not uploaded.

    ``request.url_for`` honours uvicorn's ``--proxy-headers``, so behind Caddy
    the client receives the public ``https://fretfight.online/...`` address
    rather than the internal container host.
    """
    preview = files_by_role.get(PREVIEW_ROLE)
    if preview is None:
        return None
    return str(
        request.url_for(
            "download_published_song_file",
            slug=song.slug,
            file_id=str(preview.id),
        )
    )


def _public_assets(song: Song, files_by_role: dict[str, SongFile]) -> SongAssetsResponse:
    def optional(role: str) -> SongFileResponse | None:
        stored_file = files_by_role.get(role)
        return _public_file_response(song, stored_file) if stored_file is not None else None

    return SongAssetsResponse(
        midi=optional("midi"),
        stems=SongStemsResponse(
            drums=optional("drums"),
            bass=optional("bass"),
            guitar=optional("guitar"),
            others=optional("others"),
        ),
        instrumental=optional("instrumental"),
    )


def _apply_public_visuals(song: Song, result: SongSummaryResponse) -> None:
    """Expose the selected character/stage as additive catalogue fields.

    The URLs stay origin-relative (``/media/characters/...``); the desktop
    client joins them with its configured server origin, exactly like the other
    media paths. Every field is ``None`` when the song has no selection.
    """
    character = song.character
    stage = song.stage
    result.character_name = character.name if character is not None else None
    result.character_sheet_url = (
        character_sheet_url(character.sheet_key) if character is not None else None
    )
    result.stage_name = stage.name if stage is not None else None
    result.stage_background_url = (
        stage_background_url(stage.background_key) if stage is not None else None
    )


def _public_summary(
    song: Song,
    files_by_role: dict[str, SongFile],
    request: Request,
    *,
    is_test: bool = False,
) -> SongSummaryResponse:
    result = SongSummaryResponse.model_validate(song)
    result.preview_url = _preview_url(request, song, files_by_role)
    result.readiness = build_readiness(files_by_role, song.audio_mode)
    result.is_test = is_test
    _apply_public_visuals(song, result)
    return result


@router.get("", response_model=SongListResponse, summary="List published songs")
def list_songs(
    request: Request,
    search: str | None = Query(default=None, min_length=1, max_length=100, description="Search title, artist, or slug"),
    genre: str | None = Query(default=None, min_length=1, max_length=80),
    difficulty: int | None = Query(default=None, ge=1, le=10),
    include_drafts: bool = Query(
        default=False,
        description=(
            "Admin only: also return unpublished drafts. Ignored for anonymous "
            "or non-admin requests, so the public catalogue never changes."
        ),
    ),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    current_user: User | None = Depends(get_song_read_user),
) -> SongListResponse:
    """Published songs, plus test songs of the caller and admin drafts.

    Visibility (applied in SQL, so list and per-song checks share one rule):

    * anonymous -> published songs without testers;
    * signed-in player -> those, plus a published *test* song they are listed
      for in ``song_access``;
    * administrator -> the same rule as a player, plus *everything* (drafts
      included) with ``include_drafts=1``.

    The token alone never expands the catalogue. ``include_drafts`` is the
    administrator's explicit preview flag, and a published test song follows the
    logic of a test tower: being listed in ``song_access`` is what makes it
    visible, for an administrator account exactly like any other.

    Songs holding a Daily Challenge slot (``daily_weekday IS NOT NULL``) are not
    part of the ordinary catalogue. They stay reachable by slug — see
    :func:`get_song` — because the client downloads their assets to play the
    official daily attempt. Archived songs (``archived_at IS NOT NULL``) are
    never served, but their results stay in the database.
    """
    include_unpublished = (
        include_drafts and current_user is not None and current_user.is_admin
    )
    filters = [
        song_catalogue_clause(current_user, include_drafts=include_unpublished),
        Song.daily_weekday.is_(None),
        Song.archived_at.is_(None),
    ]
    if search:
        term = f"%{search.strip()}%"
        filters.append((Song.title.ilike(term)) | (Song.slug.ilike(term)) | (Song.artist.ilike(term)))
    if genre:
        filters.append(func.lower(Song.genre) == genre.strip().lower())
    if difficulty is not None:
        filters.append(Song.difficulty == difficulty)

    total = db.scalar(select(func.count()).select_from(Song).where(*filters)) or 0
    songs = db.scalars(
        select(Song)
        .where(*filters)
        # The game appends these items in the order returned, so this clause is
        # the Practice catalogue order the administrator edits in the panel.
        .order_by(*SONG_ORDER)
        .limit(limit)
        .offset(offset)
    ).all()
    files_by_song = load_active_files_by_song(db, (song.id for song in songs))
    counts = song_access_counts(db, (song.id for song in songs))
    items = [
        _public_summary(
            song,
            files_by_song.get(song.id, {}),
            request,
            is_test=counts.get(song.id, 0) > 0,
        )
        for song in songs
    ]
    return SongListResponse(items=items, total=total, limit=limit, offset=offset)


@router.get("/{slug}", response_model=SongDetailResponse, summary="Get a published song")
def get_song(
    slug: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User | None = Depends(get_song_read_user),
) -> SongDetailResponse:
    # A daily-challenge song is hidden from the catalogue list but must stay
    # resolvable here: the client calls this endpoint (without a token) to get
    # the asset URLs of the song of the day. An unpublished draft is served only
    # to an administrator (draft preview in the desktop client); a published
    # test song only to its listed testers (and any administrator). An archived
    # song is not public at all — not even for an admin, because the admin
    # workflow has its own ``/admin/songs/{id}`` endpoints — its results remain,
    # but its assets are no longer distributed.
    song = db.scalar(
        select(Song).where(
            Song.slug == slug,
            Song.archived_at.is_(None),
        )
    )
    if song is None or not song_is_visible(db, song, current_user):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")

    # Serve only the active version of each role. Archived uploads stay
    # downloadable by id but never replace the published asset set; an admin
    # can switch versions with ``POST /admin/songs/{id}/files/{file_id}/activate``.
    files_by_role = load_active_files_by_song(db, [song.id]).get(song.id, {})

    result = SongDetailResponse.model_validate(song)
    result.preview_url = _preview_url(request, song, files_by_role)
    result.readiness = build_readiness(files_by_role, song.audio_mode)
    result.is_test = song_access_counts(db, [song.id]).get(song.id, 0) > 0
    _apply_public_visuals(song, result)
    result.files = [
        _public_file_response(song, files_by_role[role])
        for role in ASSET_ROLES
        if role in files_by_role
    ]
    result.assets = _public_assets(song, files_by_role)

    # Chart (additive): the tablature/technique source of truth. A song without
    # one keeps working through the MIDI fallback, so this never fails a detail
    # lookup.
    chart = db.scalar(select(SongChart).where(SongChart.song_id == song.id))
    if chart is not None:
        result.chart_revision = chart.revision
        result.chart_url = str(
            request.url_for("get_song_chart", slug=song.slug)
        )
    return result


@router.get(
    "/{slug}/chart",
    response_model=ChartDocument,
    summary="Get the annotated chart of a published song",
)
def get_song_chart(
    slug: str,
    db: Session = Depends(get_db),
    current_user: User | None = Depends(get_song_read_user),
) -> ChartDocument:
    """Return the ``ffchart`` document the client renders and scores from.

    Visibility matches the detail and download routes exactly: drafts are
    admin-only, a published test song is visible to its testers, an archived
    song is invisible to everybody, and anything else answers **404** (never
    403). A song without a chart also answers 404 ``Chart not found``; the
    client then falls back to the MIDI parsing it has always used.

    An old MIDI-seeded chart whose notes all sit on the high string is repaired
    on the first read (the client ignores such strings and would show one row),
    then stored, so the game sees the same fingering as the editor.
    """
    song = db.scalar(
        select(Song).where(
            Song.slug == slug,
            Song.archived_at.is_(None),
        )
    )
    if song is None or not song_is_visible(db, song, current_user):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")

    chart = db.scalar(select(SongChart).where(SongChart.song_id == song.id))
    if chart is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chart not found")

    chart = repair_stored_midi_chart(db, song, chart)
    return ChartDocument.model_validate(chart.data)


@router.get(
    "/{slug}/files/{file_id}/download",
    summary="Download a file belonging to a published song",
)
def download_published_song_file(
    slug: str,
    file_id: UUID,
    db: Session = Depends(get_db),
    current_user: User | None = Depends(get_song_read_user),
) -> FileResponse:
    # Draft files are downloadable only by an administrator (draft preview) and
    # test-song files only by the listed testers; archived songs stay
    # unreachable here — the admin panel has its own
    # ``/admin/songs/{id}/files/{file_id}/download`` route.
    song = db.scalar(
        select(Song).where(
            Song.slug == slug,
            Song.archived_at.is_(None),
        )
    )
    if song is None or not song_is_visible(db, song, current_user):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")

    record = db.scalar(
        select(SongFile).where(
            SongFile.id == file_id,
            SongFile.song_id == song.id,
            SongFile.role.in_(PUBLIC_DOWNLOAD_ROLES),
        )
    )
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song file not found")

    storage_root = settings.song_files_dir.resolve()
    target = (storage_root / record.object_key).resolve()
    if not target.is_relative_to(storage_root) or not target.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Stored song file not found")

    return FileResponse(
        path=target,
        media_type=record.content_type,
        filename=f"{song.slug}{'.mid' if record.role == 'midi' else '.mp3'}",
    )
