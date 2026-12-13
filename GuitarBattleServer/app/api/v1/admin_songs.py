import hashlib
import os
import uuid
from collections.abc import Sequence
from pathlib import Path
from app.models.song_midi import SongMidiAnalysis, SongMidiNote, SongMidiTempoChange
from app.schemas.midi_analysis import MidiAnalysisResponse, MidiNoteResponse, MidiTempoChangeResponse
from app.services.midi_parser import MidiParseError, parse_midi
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.api.v1.auth import get_current_user
from app.config import settings
from app.database import get_db
from app.models.gameplay_visuals import StageLevel, UiCharacter
from app.models.song import Song, SongFile
from app.models.song_chart import SongChart
from app.models.song_midi import SongMidiAnalysis, SongMidiNote, SongMidiTempoChange
from app.models.user import User
from app.schemas.admin_songs import (
    AdminSongAccessUpdate,
    AdminSongAssetsResponse,
    AdminSongCreate,
    AdminSongDetailResponse,
    AdminSongFileResponse,
    AdminSongListResponse,
    AdminSongOrderUpdate,
    AdminSongResponse,
    AdminSongStemsResponse,
    AdminSongUpdate,
)
from app.schemas.song_chart import AdminSongChartResponse, ChartDocument
from app.services.daily_slots import apply_song_weekday
from app.services.mp3_upload import has_mp3_extension, looks_like_mp3
from app.services.gameplay_media import character_sheet_url, stage_background_url
from app.services.guitar_pro import (
    GUITAR_PRO_EXTENSIONS,
    UNSUPPORTED_EXTENSIONS,
    GuitarProParseError,
    GuitarProUnsupportedFormat,
    parse_guitar_pro_document,
    render_midi,
)
from app.services.song_chart import (
    SOURCE_GUITAR_PRO,
    SOURCE_MANUAL,
    SOURCE_MIDI,
    apply_recommended_tuning,
    chart_from_document,
    chart_from_midi,
    load_chart,
    repair_stored_midi_chart,
    store_chart,
)
from app.services.song_access import (
    add_song_access,
    remove_song_access,
    song_access_counts,
    song_access_users,
    song_status,
)
from app.services.song_archive import SongUsage, archive_song, restore_song, song_usage
from app.services.song_order import SONG_ORDER, next_sort_order
from app.services.song_assets import (
    AUDIO_ROLES,
    INSTRUMENTAL_ROLE,
    PREVIEW_ROLE,
    build_readiness,
    deactivate_role_files,
    load_active_files_by_song,
)

router = APIRouter(prefix="/admin/songs", tags=["admin: songs"])

def require_admin(current_user: User = Depends(get_current_user)) -> User:
    if not current_user.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Administrator access required")
    return current_user


def _admin_file_response(song_id: UUID, stored_file: SongFile) -> AdminSongFileResponse:
    result = AdminSongFileResponse.model_validate(stored_file)
    result.download_url = (
        f"{settings.api_v1_prefix}/admin/songs/{song_id}/files/{stored_file.id}/download"
    )
    return result


def _apply_admin_visuals(song: Song, result: AdminSongResponse) -> None:
    """Fill the optional character/stage fields from the relationships."""
    character = song.character
    stage = song.stage
    result.character_id = song.character_id
    result.character_name = character.name if character is not None else None
    result.character_sheet_url = (
        character_sheet_url(character.sheet_key) if character is not None else None
    )
    result.stage_id = song.stage_id
    result.stage_name = stage.name if stage is not None else None
    result.stage_background_url = (
        stage_background_url(stage.background_key) if stage is not None else None
    )


def _validate_song_visuals(
    db: Session,
    character_id: UUID | None,
    stage_id: UUID | None,
) -> None:
    """Reject unknown character and stage IDs with a clear 422.

    ``character_id``/``stage_id`` come straight from the admin form and are
    independent selections: since migration ``0025`` a stage is a standalone
    background and no longer belongs to a character, so any pair is valid.
    """
    character = db.get(UiCharacter, character_id) if character_id is not None else None
    if character_id is not None and character is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Selected character does not exist",
        )
    stage = db.get(StageLevel, stage_id) if stage_id is not None else None
    if stage_id is not None and stage is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Selected stage does not exist",
        )


def _apply_admin_status(
    result: AdminSongResponse,
    access_count: int,
    access_users: list | None = None,
) -> None:
    """Fill the derived publication fields (additive, admin-only)."""
    count = int(access_count or 0)
    result.status = song_status(bool(result.is_published), count)
    result.is_test = count > 0
    result.access_count = count
    result.access_users = access_users


def _admin_song_response(
    song: Song,
    files_by_role: dict[str, SongFile],
    *,
    access_count: int | None = None,
    access_users: list | None = None,
) -> AdminSongResponse:
    result = AdminSongResponse.model_validate(song)
    result.readiness = build_readiness(files_by_role, song.audio_mode)
    _apply_admin_visuals(song, result)
    _apply_admin_status(result, access_count or 0, access_users)
    preview = files_by_role.get(PREVIEW_ROLE)
    # Additive field for the web admin player. The URL is the admin-only
    # download route, so it never exposes the preview outside ``/admin``.
    result.preview_url = (
        _admin_file_response(song.id, preview).download_url
        if preview is not None
        else None
    )
    return result


def _admin_song_payload(
    db: Session, song: Song, files_by_role: dict[str, SongFile]
) -> AdminSongResponse:
    """Single-song admin payload with the tester count of this song."""
    count = song_access_counts(db, [song.id]).get(song.id, 0)
    return _admin_song_response(song, files_by_role, access_count=count)


def _usage_conflict_detail(usage: SongUsage) -> str:
    """409 explanation with counts, so support can see what blocks the delete."""
    counts = ", ".join(f"{name}={value}" for name, value in usage.as_detail().items())
    return (
        "Song cannot be deleted because player results reference it "
        f"({counts}); archive it instead"
    )


def _admin_song_detail(
    song: Song,
    files_by_role: dict[str, SongFile],
    all_files: Sequence[SongFile] | None = None,
    *,
    access_count: int | None = None,
    access_users: list | None = None,
) -> AdminSongDetailResponse:
    result = AdminSongDetailResponse.model_validate(song)
    result.readiness = build_readiness(files_by_role, song.audio_mode)
    _apply_admin_visuals(song, result)
    _apply_admin_status(result, access_count or 0, access_users)

    def optional(role: str) -> AdminSongFileResponse | None:
        stored_file = files_by_role.get(role)
        return _admin_file_response(song.id, stored_file) if stored_file is not None else None

    result.assets = AdminSongAssetsResponse(
        midi=optional("midi"),
        stems=AdminSongStemsResponse(
            drums=optional("drums"),
            bass=optional("bass"),
            guitar=optional("guitar"),
            others=optional("others"),
        ),
        instrumental=optional(INSTRUMENTAL_ROLE),
        preview=optional(PREVIEW_ROLE),
    )
    # Mirrors ``assets.preview.download_url`` so the web admin can start the
    # player from either the list or the detail response.
    result.preview_url = result.assets.preview.download_url if result.assets.preview else None
    result.files = [
        _admin_file_response(song.id, stored_file) for stored_file in (all_files or [])
    ]
    return result

@router.get("", response_model=AdminSongListResponse, summary="List all songs, including drafts and archived")
def list_all_songs(
    search: str | None = Query(default=None, min_length=1, max_length=100),
    published: bool | None = Query(default=None, description="Filter by publication status"),
    archived: bool | None = Query(
        default=None,
        description="Filter by archive state: true = only archived, false = only active",
    ),
    limit: int = Query(default=20, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> AdminSongListResponse:
    """Every song, drafts and archived included, in the **catalogue order**.

    The order is ``(sort_order, created_at, id)`` — the same clause the player
    list and the game use — so the table in the panel is the Practice order the
    administrator edits with ``PUT /admin/songs/order``. Search and the
    ``published``/``archived`` filters narrow the page but never re-sort it, so
    an arrow move always means "earlier/later in the catalogue".
    """
    filters = []
    if search:
        term = f"%{search.strip()}%"
        filters.append(or_(Song.title.ilike(term), Song.slug.ilike(term), Song.artist.ilike(term)))
    if published is not None:
        filters.append(Song.is_published.is_(published))
    if archived is not None:
        filters.append(
            Song.archived_at.is_not(None) if archived else Song.archived_at.is_(None)
        )
    total = db.scalar(select(func.count()).select_from(Song).where(*filters)) or 0
    items = db.scalars(select(Song).where(*filters).order_by(*SONG_ORDER).limit(limit).offset(offset)).all()
    files_by_song = load_active_files_by_song(db, (song.id for song in items))
    counts = song_access_counts(db, (song.id for song in items))
    responses = [
        _admin_song_response(
            song,
            files_by_song.get(song.id, {}),
            access_count=counts.get(song.id, 0),
        )
        for song in items
    ]
    return AdminSongListResponse(items=responses, total=total, limit=limit, offset=offset)

@router.put(
    "/order",
    response_model=AdminSongListResponse,
    summary="Set the Practice catalogue order of songs",
)
def reorder_songs(
    payload: AdminSongOrderUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> AdminSongListResponse:
    """Assign ``sort_order = 0..n-1`` in the order of ``song_ids``, atomically.

    ``song_ids`` is the catalogue order the administrator wants: the first id
    becomes position ``0``, the second ``1``, and so on. Both ``GET /songs`` and
    ``GET /admin/songs`` sort by ``(sort_order, created_at, id)``, and the game
    shows the catalogue in the order the API returns, so one call is all that is
    needed to change the Practice list — no client release.

    Rules:

    * duplicates in ``song_ids`` -> **422** (the schema rejects the body);
    * an unknown id -> **404** and *nothing* is written: every id is resolved
      before the first assignment, and the single commit at the end applies all
      positions or none;
    * songs that are not in the list keep their own ``sort_order``. Send the
      whole catalogue to fully control the order; sending one page repositions
      only that page (the remaining songs keep their numbers, and ties are then
      broken by ``created_at``/``id``);
    * visibility and ``Song.version`` are untouched: this is presentation only,
      no asset re-download is triggered.

    The response is the whole catalogue in the new order (the same payload as
    ``GET /admin/songs`` without filters), so the panel can re-render directly.
    """
    songs = db.scalars(select(Song).where(Song.id.in_(payload.song_ids))).all()
    by_id = {song.id: song for song in songs}
    missing = [str(song_id) for song_id in payload.song_ids if song_id not in by_id]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Unknown song ids: " + ", ".join(missing),
        )

    for position, song_id in enumerate(payload.song_ids):
        by_id[song_id].sort_order = position
    db.commit()

    ordered = db.scalars(select(Song).order_by(*SONG_ORDER)).all()
    files_by_song = load_active_files_by_song(db, (song.id for song in ordered))
    counts = song_access_counts(db, (song.id for song in ordered))
    return AdminSongListResponse(
        items=[
            _admin_song_response(
                song,
                files_by_song.get(song.id, {}),
                access_count=counts.get(song.id, 0),
            )
            for song in ordered
        ],
        total=len(ordered),
        limit=len(ordered),
        offset=0,
    )


@router.post("", response_model=AdminSongResponse, status_code=status.HTTP_201_CREATED, summary="Create a song draft")
def create_song(payload: AdminSongCreate, db: Session = Depends(get_db), _: User = Depends(require_admin)) -> AdminSongResponse:
    _validate_song_visuals(db, payload.character_id, payload.stage_id)
    # A new song always lands at the end of the catalogue; ``sort_order = 0``
    # stays the "unset" value for rows written outside this API.
    song = Song(
        **payload.model_dump(),
        is_published=False,
        version=1,
        sort_order=next_sort_order(db),
    )
    db.add(song)
    try:
        db.flush()
        # ``daily_weekday`` is kept in sync with ``daily_slots`` in the same
        # transaction, so the song is scheduled (or not) as soon as it exists.
        apply_song_weekday(db, song)
        db.commit()
        db.refresh(song)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Song slug already exists")
    return _admin_song_payload(db, song, {})

@router.get("/{song_id}", response_model=AdminSongDetailResponse, summary="Get a song, including drafts")
def get_admin_song(song_id: UUID, db: Session = Depends(get_db), _: User = Depends(require_admin)) -> AdminSongDetailResponse:
    song = db.get(Song, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")
    files_by_role = load_active_files_by_song(db, [song.id]).get(song.id, {})
    all_files = db.scalars(
        select(SongFile)
        .where(SongFile.song_id == song.id)
        .order_by(SongFile.created_at.desc(), SongFile.id.asc())
    ).all()
    return _admin_song_detail(
        song,
        files_by_role,
        all_files,
        access_count=song_access_counts(db, [song.id]).get(song.id, 0),
        access_users=song_access_users(db, song.id),
    )

@router.patch("/{song_id}", response_model=AdminSongResponse, summary="Update song metadata")
def update_song(song_id: UUID, payload: AdminSongUpdate, db: Session = Depends(get_db), _: User = Depends(require_admin)) -> AdminSongResponse:
    song = db.get(Song, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        files_by_role = load_active_files_by_song(db, [song.id]).get(song.id, {})
        return _admin_song_payload(db, song, files_by_role)
    non_nullable_fields = {
        "slug",
        "title",
        "genre",
        "bpm",
        "time_signature_numerator",
        "time_signature_denominator",
        "difficulty",
        "duration_seconds",
        "audio_mode",
        "sort_order",
    }
    if any(key in non_nullable_fields and value is None for key, value in changes.items()):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Required song fields cannot be null")
    if changes.get("daily_weekday") is not None and song.archived_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Archived songs cannot be scheduled for the Daily Challenge",
        )
    if "character_id" in changes or "stage_id" in changes:
        effective_character = (
            changes["character_id"]
            if "character_id" in changes
            else song.character_id
        )
        effective_stage = (
            changes["stage_id"] if "stage_id" in changes else song.stage_id
        )
        _validate_song_visuals(db, effective_character, effective_stage)
    for key, value in changes.items():
        setattr(song, key, value)
    # ``Song.version`` is the client's asset cache key. A pure ordering change
    # (and only that) leaves every file untouched, so it must not force a
    # re-download; every other edit keeps bumping it.
    if set(changes) != {"sort_order"}:
        song.version += 1
    try:
        if "daily_weekday" in changes:
            # Setting the weekday schedules the song (moving it out of its old
            # slot if needed); setting it to null removes it from every slot.
            apply_song_weekday(db, song)
        db.commit()
        db.refresh(song)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Song slug already exists")
    files_by_role = load_active_files_by_song(db, [song.id]).get(song.id, {})
    return _admin_song_payload(db, song, files_by_role)

@router.post("/{song_id}/publish", response_model=AdminSongResponse, summary="Publish a song")
def publish_song(song_id: UUID, db: Session = Depends(get_db), _: User = Depends(require_admin)) -> AdminSongResponse:
    song = db.get(Song, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")
    if song.archived_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Restore the song from the archive before publishing it",
        )
    song.is_published = True
    db.commit()
    db.refresh(song)
    files_by_role = load_active_files_by_song(db, [song.id]).get(song.id, {})
    return _admin_song_payload(db, song, files_by_role)

@router.post("/{song_id}/unpublish", response_model=AdminSongResponse, summary="Unpublish a song")
def unpublish_song(song_id: UUID, db: Session = Depends(get_db), _: User = Depends(require_admin)) -> AdminSongResponse:
    song = db.get(Song, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")
    song.is_published = False
    db.commit()
    db.refresh(song)
    files_by_role = load_active_files_by_song(db, [song.id]).get(song.id, {})
    return _admin_song_payload(db, song, files_by_role)

@router.delete(
    "/{song_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Archive a song (or delete it permanently when it was never played)",
)
def delete_song(
    song_id: UUID,
    permanent: bool = Query(
        default=False,
        description=(
            "Physically delete the row. Allowed only when the song has no user "
            "results; otherwise the request fails with 409 and nothing is removed."
        ),
    ),
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> Response:
    """Never destroys player data.

    By default the song is *archived*: it keeps its ``id``, its results, its
    personal bests and its daily history, while disappearing from the public
    catalogue and from new game sessions. ``permanent=true`` is the explicit
    escape hatch for a song that was never played (a mistyped draft); it is
    refused as soon as any result references the song.
    """
    song = db.get(Song, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")

    if not permanent:
        archive_song(db, song)
        db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    usage = song_usage(db, song.id)
    if usage.has_user_results:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_usage_conflict_detail(usage),
        )

    # Scheduling is the only non-result reference removed with the song; the
    # RESTRICT foreign keys still refuse the delete if anything was missed.
    archive_song(db, song)
    db.delete(song)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Song cannot be deleted because player results reference it; "
                "archive it instead"
            ),
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{song_id}/archive",
    response_model=AdminSongResponse,
    summary="Hide a song from the catalogue, keeping every result",
)
def archive_song_endpoint(
    song_id: UUID,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> AdminSongResponse:
    """Explicit archive route used by the web admin; ``DELETE`` does the same."""
    song = db.get(Song, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")
    archive_song(db, song)
    db.commit()
    db.refresh(song)
    files_by_role = load_active_files_by_song(db, [song.id]).get(song.id, {})
    return _admin_song_payload(db, song, files_by_role)


@router.post(
    "/{song_id}/restore",
    response_model=AdminSongResponse,
    summary="Bring an archived song back as a draft",
)
def restore_song_endpoint(
    song_id: UUID,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> AdminSongResponse:
    """Clears ``archived_at``. The song stays unpublished until it is published."""
    song = db.get(Song, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")
    restore_song(db, song)
    db.commit()
    db.refresh(song)
    files_by_role = load_active_files_by_song(db, [song.id]).get(song.id, {})
    return _admin_song_payload(db, song, files_by_role)


@router.post(
    "/{song_id}/files/midi",
    response_model=AdminSongFileResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a MIDI or Guitar Pro file for a song",
)
async def upload_song_midi(
    song_id: UUID,
    file: UploadFile = File(..., description="Standard MIDI (.mid/.midi) or Guitar Pro (.gp3/.gp4/.gp5/.gp/.gp7) file"),
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> SongFile:
    song = db.get(Song, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")

    original_name = Path(file.filename or "").name
    suffix = Path(original_name).suffix.lower()
    if suffix in UNSUPPORTED_EXTENSIONS:
        # Guitar Pro 6 is a proprietary BCFZ container, not a ZIP. Fail with a
        # clear export instruction instead of a generic "invalid file" error.
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=(
                "Guitar Pro 6 (.gpx) files are not supported. "
                "Export the tab as .gp5 or .gp (Guitar Pro 7 or newer) and upload it again."
            ),
        )
    if suffix not in {".mid", ".midi"} | GUITAR_PRO_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Only .mid, .midi, .gp3, .gp4, .gp5, .gp and .gp7 files are accepted",
        )

    # Read at most the configured limit plus one byte to reject oversized uploads safely.
    data = await file.read(settings.max_midi_upload_bytes + 1)
    if len(data) > settings.max_midi_upload_bytes:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="MIDI/Guitar Pro file exceeds the 20 MiB upload limit")

    if suffix in GUITAR_PRO_EXTENSIONS:
        # A Guitar Pro upload produces two things in one request: the chart
        # (the source of truth for tabs, techniques and scoring) and the MIDI
        # backing generated from it. Both come from the same parsed document,
        # so they cannot disagree.
        try:
            document = parse_guitar_pro_document(
                data,
                original_name,
                fallback_bpm=float(song.bpm) if song.bpm else None,
            )
            chart_payload = chart_from_document(document, source=SOURCE_GUITAR_PRO)
            data = render_midi(document)
            # Player-facing hint: the tuning the GP file is written in. Only
            # fills an empty field; an administrator's own value wins.
            apply_recommended_tuning(song, chart_payload)
        except GuitarProUnsupportedFormat as exc:
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail=str(exc),
            ) from exc
        except GuitarProParseError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
    else:
        chart_payload = None
        if len(data) < 14 or data[:4] != b"MThd":
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="File does not have a valid Standard MIDI header")
        header_length = int.from_bytes(data[4:8], "big")
        if header_length < 6 or len(data) < 8 + header_length:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid MIDI header length")
        # Seed a base chart so the editor opens fully populated. A MIDI has no
        # technique information, so every note starts as ``none``; the editor
        # corrects string/fret and adds H/P/slide/dead. A parse failure must
        # not reject the upload: the MIDI itself is still valid.
        try:
            parsed = parse_midi(
                data,
                fallback_bpm=float(song.bpm) if song.bpm else None,
            )
            if parsed["notes"]:
                chart_payload = chart_from_midi(
                    parsed,
                    bpm=float(parsed["bpm"] or song.bpm or 120.0),
                    numerator=int(song.time_signature_numerator or 4),
                    denominator=int(song.time_signature_denominator or 4),
                )
        except MidiParseError:
            chart_payload = None

    file_id = uuid.uuid4()
    relative_key = f"{song_id}/{file_id}.mid"
    storage_root = settings.song_files_dir.resolve()
    target = (storage_root / relative_key).resolve()
    if not target.is_relative_to(storage_root):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid storage path")

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as destination:
            destination.write(data)
    except OSError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Could not store uploaded MIDI file") from exc

    record = SongFile(
        id=file_id,
        song_id=song_id,
        role="midi",
        object_key=relative_key,
        content_type="audio/midi",
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        is_active=True,
    )
    # The new upload wins, but it must be the only active MIDI version: the
    # previous one stays downloadable as an archive.
    deactivate_role_files(db, song_id, "midi", keep_file_id=file_id)
    db.add(record)
    # The chart is written in the same transaction as the MIDI file. No MIDI
    # regeneration: the bytes stored above are already the render of this
    # chart (Guitar Pro) or the source of the seed (MIDI upload).
    if chart_payload:
        store_chart(
            db,
            song,
            chart_payload,
            source=(
                SOURCE_GUITAR_PRO
                if suffix in GUITAR_PRO_EXTENSIONS
                else SOURCE_MIDI
            ),
            regenerate_midi=False,
            bump_song_version=False,
        )
    # Song.version is the content/cache version clients use for offline assets.
    # Bump it in the same transaction as the new file record.
    song.version += 1
    try:
        db.commit()
        db.refresh(record)
    except Exception:
        db.rollback()
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    finally:
        await file.close()
    return record


@router.post(
    "/{song_id}/files/audio/{role}",
    response_model=AdminSongFileResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload an MP3 stem or the song preview",
)
async def upload_song_audio_stem(
    song_id: UUID,
    role: str,
    file: UploadFile = File(..., description="MP3 file (.mp3): a stem or the preview mix"),
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> SongFile:
    """Upload one MP3 asset of a song.

    ``role`` is one of the four gameplay stems, ``instrumental`` (the single
    full mix used when ``songs.audio_mode == "instrumental"``) or ``preview`` —
    the optional full mix used by non-gameplay song screens. Previews share the
    stem rules (MP3 only, same size limit, versioning: the new upload becomes the
    active file and the previous one stays archived), but they are excluded from
    readiness and publication requirements.
    """
    song = db.get(Song, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")

    role = role.strip().lower()
    if role not in {*AUDIO_ROLES, PREVIEW_ROLE}:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Audio role must be one of: "
                + ", ".join((*AUDIO_ROLES, PREVIEW_ROLE))
            ),
        )

    original_name = Path(file.filename or "").name
    if not has_mp3_extension(original_name):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Only .mp3 audio files are accepted for stems and previews",
        )

    data = await file.read(settings.max_audio_upload_bytes + 1)
    if len(data) > settings.max_audio_upload_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="MP3 file exceeds the configured 100 MiB upload limit",
        )
    if not looks_like_mp3(data):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="File does not appear to contain MP3 audio",
        )

    file_id = uuid.uuid4()
    relative_key = f"{song_id}/{file_id}.mp3"
    storage_root = settings.song_files_dir.resolve()
    target = (storage_root / relative_key).resolve()
    if not target.is_relative_to(storage_root):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid storage path")

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as destination:
            destination.write(data)
    except OSError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not store uploaded MP3 file",
        ) from exc

    record = SongFile(
        id=file_id,
        song_id=song_id,
        role=role,
        object_key=relative_key,
        content_type="audio/mpeg",
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        is_active=True,
    )
    deactivate_role_files(db, song_id, role, keep_file_id=file_id)
    db.add(record)
    # ``Song.version`` drives the client cache of *gameplay* assets (MIDI and
    # stems). A preview is not part of that download set, so bumping the version
    # would force every player to re-download unchanged stems. Stems and MIDI
    # still bump it in the same transaction as their file record.
    if role != PREVIEW_ROLE:
        song.version += 1
    try:
        db.commit()
        db.refresh(record)
    except Exception:
        db.rollback()
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    finally:
        await file.close()
    return record


@router.delete(
    "/{song_id}/files/preview",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete the song preview",
)
def delete_song_preview(
    song_id: UUID,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> Response:
    """Remove every stored preview version of the song.

    Idempotent: a song without a preview (or without any song at all being
    requested twice) answers ``204`` and changes nothing. Only ``preview`` rows
    are removed; MIDI, stems, scores, XP, ratings and results are untouched.
    ``Song.version`` is left alone: it versions the gameplay asset set, and a
    preview is not part of it.
    """
    song = db.get(Song, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")

    previews = db.scalars(
        select(SongFile).where(
            SongFile.song_id == song_id,
            SongFile.role == PREVIEW_ROLE,
        )
    ).all()
    if not previews:
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    object_keys = [record.object_key for record in previews]
    for record in previews:
        db.delete(record)
    db.commit()

    # Files are removed after the transaction: a failed commit leaves the rows
    # and their files consistent. A missing file never blocks the endpoint.
    storage_root = settings.song_files_dir.resolve()
    for object_key in object_keys:
        target = (storage_root / object_key).resolve()
        if not target.is_relative_to(storage_root):
            continue
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
    return Response(status_code=status.HTTP_204_NO_CONTENT)


#: Roles the admin may remove completely. ``preview`` keeps its dedicated
#: route above; the generic route accepts it too, so there is one code path.
DELETABLE_FILE_ROLES = ("midi", *AUDIO_ROLES, PREVIEW_ROLE)


@router.delete(
    "/{song_id}/files/{role}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete every stored version of one file role",
)
def delete_song_file_role(
    song_id: UUID,
    role: str,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> Response:
    """Remove **all** versions of ``role`` from the song.

    Covers ``midi``, the four stems, ``instrumental`` and ``preview``:

    * MIDI deletion also removes the derived analysis rows (``song_midi_notes``,
      ``song_midi_tempo_changes``, ``song_midi_analyses``), because they are
      keyed by the deleted ``song_files.id`` and would otherwise be unreachable.
    * ``Song.version`` is bumped for every gameplay role (MIDI included) so the
      clients drop their cached chart/stems; a preview is outside the gameplay
      asset set and does not bump it.
    * Idempotent: a role that is already absent answers ``204``.
    * Unknown song -> 404, unknown role -> 422.
    * ``is_published`` is deliberately **not** changed: a published song whose
      MIDI was deleted stays published (its history and results stay valid),
      but readiness reports ``is_playable=false`` and the catalogue/start path
      must not offer it. The admin UI shows the warning; the administrator
      decides whether to unpublish.
    """
    song = db.get(Song, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")

    normalized = role.strip().lower()
    if normalized not in DELETABLE_FILE_ROLES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "File role must be one of: "
                + ", ".join(DELETABLE_FILE_ROLES)
            ),
        )

    records = db.scalars(
        select(SongFile).where(
            SongFile.song_id == song_id,
            SongFile.role == normalized,
        )
    ).all()
    if not records:
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    object_keys = [record.object_key for record in records]
    if normalized == "midi":
        file_ids = [record.id for record in records]
        # Deleting the analysis explicitly keeps the rows in sync even if a
        # database was created before the ON DELETE CASCADE existed.
        db.execute(
            delete(SongMidiNote).where(SongMidiNote.song_file_id.in_(file_ids))
        )
        db.execute(
            delete(SongMidiTempoChange).where(
                SongMidiTempoChange.song_file_id.in_(file_ids)
            )
        )
        db.execute(
            delete(SongMidiAnalysis).where(SongMidiAnalysis.song_file_id.in_(file_ids))
        )

    for record in records:
        db.delete(record)
    if normalized != PREVIEW_ROLE:
        song.version += 1
    db.commit()

    # Files are removed after the transaction: a failed commit leaves the rows
    # and their files consistent. A missing file never blocks the endpoint.
    storage_root = settings.song_files_dir.resolve()
    for object_key in object_keys:
        target = (storage_root / object_key).resolve()
        if not target.is_relative_to(storage_root):
            continue
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{song_id}/files",
    response_model=list[AdminSongFileResponse],
    summary="List files attached to a song",
)
def list_song_files(
    song_id: UUID,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> list[SongFile]:
    if db.get(Song, song_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")
    return db.scalars(
        select(SongFile)
        .where(SongFile.song_id == song_id)
        .order_by(SongFile.created_at.desc(), SongFile.id.asc())
    ).all()


@router.post(
    "/{song_id}/files/{file_id}/activate",
    response_model=AdminSongFileResponse,
    summary="Make a stored file the published version of its role",
)
def activate_song_file(
    song_id: UUID,
    file_id: UUID,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> AdminSongFileResponse:
    """Switch the active version of ``(song, role)`` to ``file_id``.

    Every other file of the same role is archived in the same transaction, so
    the public API always serves exactly one version per role. ``Song.version``
    is bumped because clients cache downloadable assets by that value.
    """
    song = db.get(Song, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")

    record = db.scalar(
        select(SongFile).where(SongFile.id == file_id, SongFile.song_id == song_id)
    )
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song file not found")

    deactivate_role_files(db, song_id, record.role, keep_file_id=record.id)
    record.is_active = True
    # Only gameplay assets are covered by the client's version cache; switching
    # a preview version must not force a stem re-download.
    if record.role != PREVIEW_ROLE:
        song.version += 1
    db.commit()
    db.refresh(record)
    return _admin_file_response(song_id, record)


@router.get(
    "/{song_id}/files/{file_id}/download",
    summary="Download a song file",
)
def download_song_file(
    song_id: UUID,
    file_id: UUID,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> FileResponse:
    record = db.scalar(
        select(SongFile).where(SongFile.id == file_id, SongFile.song_id == song_id)
    )
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song file not found")
    storage_root = settings.song_files_dir.resolve()
    target = (storage_root / record.object_key).resolve()
    if not target.is_relative_to(storage_root) or not target.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Stored file not found")
    return FileResponse(
        path=target,
        media_type=record.content_type,
        filename=target.name,
    )


@router.get(
    "/{song_id}/files/{file_id}/analysis",
    response_model=MidiAnalysisResponse,
    summary="Read saved MIDI analysis without parsing the file again",
)
def get_saved_song_midi_analysis(
    song_id: UUID,
    file_id: UUID,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> MidiAnalysisResponse:
    record = db.scalar(
        select(SongFile).where(
            SongFile.id == file_id,
            SongFile.song_id == song_id,
            SongFile.role == "midi",
        )
    )
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="MIDI file not found")

    analysis = db.scalar(
        select(SongMidiAnalysis).where(SongMidiAnalysis.song_file_id == file_id)
    )
    if analysis is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="MIDI has not been analyzed yet")

    max_returned_notes = 2000
    response_notes = db.scalars(
        select(SongMidiNote)
        .where(SongMidiNote.song_file_id == file_id)
        .order_by(SongMidiNote.start_tick, SongMidiNote.track_index, SongMidiNote.id)
        .limit(max_returned_notes)
    ).all()
    tempo_changes = db.scalars(
        select(SongMidiTempoChange)
        .where(SongMidiTempoChange.song_file_id == file_id)
        .order_by(SongMidiTempoChange.tick)
    ).all()
    return MidiAnalysisResponse(
        song_file_id=file_id,
        midi_format=analysis.midi_format,
        track_count=analysis.track_count,
        ticks_per_beat=analysis.ticks_per_beat,
        bpm=analysis.bpm,
        duration_seconds=analysis.duration_seconds,
        note_count=analysis.note_count,
        notes_returned=len(response_notes),
        notes_truncated=analysis.note_count > len(response_notes),
        tempo_changes=[MidiTempoChangeResponse(tick=t.tick, bpm=t.bpm) for t in tempo_changes],
        notes=[MidiNoteResponse.model_validate(note) for note in response_notes],
        parsed_at=analysis.parsed_at,
    )


@router.post(
    "/{song_id}/files/{file_id}/analyze",
    response_model=MidiAnalysisResponse,
    summary="Parse a stored MIDI file and save its notes",
)
def analyze_song_midi(
    song_id: UUID,
    file_id: UUID,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> MidiAnalysisResponse:
    record = db.scalar(
        select(SongFile).where(
            SongFile.id == file_id,
            SongFile.song_id == song_id,
            SongFile.role == "midi",
        )
    )
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="MIDI file not found")

    song = db.get(Song, song_id)
    storage_root = settings.song_files_dir.resolve()
    target = (storage_root / record.object_key).resolve()
    if not target.is_relative_to(storage_root) or not target.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Stored MIDI file not found")

    try:
        # Many exports omit set_tempo; fall back to the song tempo so the saved
        # seconds match the stems instead of the MIDI default of 120 BPM. An
        # explicit tempo event in the file still wins.
        parsed = parse_midi(
            target.read_bytes(),
            fallback_bpm=float(song.bpm) if song is not None and song.bpm else None,
        )
    except MidiParseError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Could not read stored MIDI file") from exc

    analysis = db.scalar(
        select(SongMidiAnalysis).where(SongMidiAnalysis.song_file_id == file_id)
    )
    if analysis is None:
        analysis = SongMidiAnalysis(song_file_id=file_id)
        db.add(analysis)
    analysis.midi_format = parsed["midi_format"]
    analysis.track_count = parsed["track_count"]
    analysis.ticks_per_beat = parsed["ticks_per_beat"]
    analysis.bpm = parsed["bpm"]
    analysis.duration_seconds = parsed["duration_seconds"]
    analysis.note_count = parsed["note_count"]

    # Re-running analysis replaces the previous saved notes and tempo map.
    db.query(SongMidiNote).filter(SongMidiNote.song_file_id == file_id).delete(synchronize_session=False)
    db.query(SongMidiTempoChange).filter(SongMidiTempoChange.song_file_id == file_id).delete(synchronize_session=False)
    note_rows = [SongMidiNote(song_file_id=file_id, **note) for note in parsed["notes"]]
    tempo_rows = [
        SongMidiTempoChange(song_file_id=file_id, **tempo)
        for tempo in parsed["tempo_changes"]
    ]
    db.add_all(note_rows)
    db.add_all(tempo_rows)

    # First analysis also seeds the chart, so a song whose MIDI was uploaded
    # before the chart existed can be opened in the editor without a separate
    # step. An existing chart (possibly hand-edited) is never replaced here.
    if song is not None and parsed["notes"] and load_chart(db, song_id) is None:
        store_chart(
            db,
            song,
            chart_from_midi(
                parsed,
                bpm=float(parsed["bpm"] or song.bpm or 120.0),
                numerator=int(song.time_signature_numerator or 4),
                denominator=int(song.time_signature_denominator or 4),
            ),
            source=SOURCE_MIDI,
            regenerate_midi=False,
        )

    db.commit()
    db.refresh(analysis)

    max_returned_notes = 2000
    response_notes = db.scalars(
        select(SongMidiNote)
        .where(SongMidiNote.song_file_id == file_id)
        .order_by(SongMidiNote.start_tick, SongMidiNote.track_index, SongMidiNote.id)
        .limit(max_returned_notes)
    ).all()
    return MidiAnalysisResponse(
        song_file_id=file_id,
        midi_format=analysis.midi_format,
        track_count=analysis.track_count,
        ticks_per_beat=analysis.ticks_per_beat,
        bpm=analysis.bpm,
        duration_seconds=analysis.duration_seconds,
        note_count=analysis.note_count,
        notes_returned=len(response_notes),
        notes_truncated=analysis.note_count > len(response_notes),
        tempo_changes=[
            MidiTempoChangeResponse(tick=tempo.tick, bpm=tempo.bpm)
            for tempo in db.scalars(
                select(SongMidiTempoChange)
                .where(SongMidiTempoChange.song_file_id == file_id)
                .order_by(SongMidiTempoChange.tick)
            ).all()
        ],
        notes=[MidiNoteResponse.model_validate(note) for note in response_notes],
        parsed_at=analysis.parsed_at,
    )


# ---------------------------------------------------------------------------
# Song chart (tablature, techniques, scoring)
# ---------------------------------------------------------------------------
def _chart_response(song: Song, record: SongChart) -> AdminSongChartResponse:
    return AdminSongChartResponse(
        song_id=song.id,
        revision=record.revision,
        source=record.source,
        song_version=song.version,
        updated_at=record.updated_at.isoformat() if record.updated_at else None,
        chart=ChartDocument.model_validate(record.data),
    )


@router.get(
    "/{song_id}/chart",
    response_model=AdminSongChartResponse,
    summary="Read the song chart for the tablature editor",
)
def get_admin_song_chart(
    song_id: UUID,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> AdminSongChartResponse:
    """The stored ``ffchart`` document plus the editor metadata.

    ``404`` when the song has no chart yet: the editor then offers to seed one
    from the current MIDI instead of inventing an empty tablature.
    """
    song = db.get(Song, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")

    record = load_chart(db, song_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Chart has not been created yet",
        )
    # Old MIDI seeds wrote every note on the high string (``string = 0``), which
    # the editor then drew as one row. Rebuild the positions from the stored
    # pitches the first time such a chart is opened; a chart whose notes already
    # spread is stored unchanged (the write is idempotent), and a Guitar Pro
    # chart is never touched.
    record = repair_stored_midi_chart(db, song, record)
    return _chart_response(song, record)


@router.put(
    "/{song_id}/chart",
    response_model=AdminSongChartResponse,
    summary="Validate, store and re-render a song chart",
)
def update_admin_song_chart(
    song_id: UUID,
    payload: ChartDocument,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> AdminSongChartResponse:
    """Save the edited chart and regenerate the MIDI backing from it.

    Validation is the Pydantic schema (422 with the offending field: strings
    0..5, frets 0..36, a positive duration, a known technique, a valid meter).
    The save bumps the chart revision and ``Song.version`` once, so every
    client drops its cached chart and MIDI. ``revision`` and ``source`` in the
    body are ignored: the server owns both.
    """
    song = db.get(Song, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")

    try:
        record = store_chart(
            db,
            song,
            payload.model_dump(),
            source=SOURCE_MANUAL,
        )
        db.commit()
    except OSError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_507_INSUFFICIENT_STORAGE,
            detail="Could not store the regenerated MIDI file",
        ) from exc

    db.refresh(record)
    db.refresh(song)
    return _chart_response(song, record)


@router.post(
    "/{song_id}/chart/seed",
    response_model=AdminSongChartResponse,
    summary="Create a chart from the current MIDI file",
)
def seed_admin_song_chart(
    song_id: UUID,
    overwrite: bool = Query(
        default=False,
        description="Replace an existing chart. Off by default so a seed never destroys edits.",
    ),
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> AdminSongChartResponse:
    """Auto-map every MIDI note to a string and fret.

    The mapping is deterministic (lowest playable fret, distinct strings for a
    chord) and loses no notes, but a MIDI has no technique information: every
    note starts as ``technique = none`` and the editor is where H/P, slides and
    dead notes are added. ``overwrite=false`` is the default so opening the
    editor on an unfinished song cannot wipe hand-edited techniques.
    """
    song = db.get(Song, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")

    existing = load_chart(db, song_id)
    if existing is not None and not overwrite:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Chart already exists; pass overwrite=true to replace it",
        )

    files_by_role = load_active_files_by_song(db, [song_id]).get(song_id, {})
    midi_file = files_by_role.get("midi")
    if midi_file is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Song has no MIDI file to seed the chart from",
        )

    storage_root = settings.song_files_dir.resolve()
    target = (storage_root / midi_file.object_key).resolve()
    if not target.is_relative_to(storage_root) or not target.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Stored MIDI file not found",
        )

    try:
        parsed = parse_midi(
            target.read_bytes(),
            fallback_bpm=float(song.bpm) if song.bpm else None,
        )
    except MidiParseError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except OSError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not read stored MIDI file",
        ) from exc

    if not parsed["notes"]:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="MIDI file contains no notes to seed a chart from",
        )

    chart_payload = chart_from_midi(
        parsed,
        bpm=float(parsed["bpm"] or song.bpm or 120.0),
        numerator=int(song.time_signature_numerator or 4),
        denominator=int(song.time_signature_denominator or 4),
    )
    record = store_chart(
        db,
        song,
        chart_payload,
        source=SOURCE_MIDI,
        regenerate_midi=False,
    )
    db.commit()
    db.refresh(record)
    db.refresh(song)
    return _chart_response(song, record)


@router.post(
    "/{song_id}/chart/import-guitar-pro",
    response_model=AdminSongChartResponse,
    summary="Replace the chart with a Guitar Pro file",
)
async def import_admin_song_chart_from_guitar_pro(
    song_id: UUID,
    file: UploadFile = File(
        ...,
        description="Guitar Pro file: .gp3, .gp4, .gp5, .gp or .gp7",
    ),
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> AdminSongChartResponse:
    """Editor shortcut: a Guitar Pro file becomes the chart and the MIDI backing.

    Exactly the conversion of ``POST /admin/songs/{id}/files/midi`` for a GP
    file, but applied to the chart of an existing song so the administrator does
    not have to leave the tab editor:

    * the GP document is parsed once; the chart is built from it
      (``source = guitar_pro``) and the MIDI is re-rendered from that chart, so
      the two can never disagree;
    * the active ``role=midi`` file is replaced (the previous version stays
      archived, exactly like an upload);
    * ``Song.version`` and the chart ``revision`` are each bumped **once** per
      import — one composed change, not an upload plus a save;
    * an existing chart is replaced. The editor asks for confirmation first, but
      the endpoint itself is unconditional so a scripted import needs no second
      call;
    * ``.gpx`` → 415 with the export hint, a damaged/empty GP → 422, an
      oversized file → 413, unknown song → 404.
    """
    song = db.get(Song, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")

    original_name = Path(file.filename or "").name
    suffix = Path(original_name).suffix.lower()
    if suffix in UNSUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=(
                "Guitar Pro 6 (.gpx) files are not supported. "
                "Export the tab as .gp5 or .gp (Guitar Pro 7 or newer) and upload it again."
            ),
        )
    if suffix not in GUITAR_PRO_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Only .gp3, .gp4, .gp5, .gp and .gp7 Guitar Pro files are accepted",
        )

    # The same limit and the same +1 read trick as the MIDI upload, so an
    # oversized file is rejected before anything is parsed.
    try:
        data = await file.read(settings.max_midi_upload_bytes + 1)
    finally:
        await file.close()

    if len(data) > settings.max_midi_upload_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Guitar Pro file exceeds the 20 MiB upload limit",
        )

    try:
        document = parse_guitar_pro_document(
            data,
            original_name,
            fallback_bpm=float(song.bpm) if song.bpm else None,
        )
        chart_payload = chart_from_document(document, source=SOURCE_GUITAR_PRO)
        # Fill the player-facing hint only while it is empty.
        apply_recommended_tuning(song, chart_payload)
    except GuitarProUnsupportedFormat as exc:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=str(exc)
        ) from exc
    except GuitarProParseError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    try:
        # regenerate_midi: the MIDI is rendered from the chart built above, so
        # both sides of the contract come from one parsed document.
        record = store_chart(
            db,
            song,
            chart_payload,
            source=SOURCE_GUITAR_PRO,
            regenerate_midi=True,
        )
        db.commit()
    except OSError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_507_INSUFFICIENT_STORAGE,
            detail="Could not store the imported chart or its MIDI file",
        ) from exc

    db.refresh(record)
    db.refresh(song)
    return _chart_response(song, record)


# ---------------------------------------------------------------------------
# Tester access list (a "test" song)
# ---------------------------------------------------------------------------
@router.post(
    "/{song_id}/access",
    response_model=AdminSongResponse,
    summary="Grant access to a test song",
)
def add_song_access_route(
    song_id: UUID,
    payload: AdminSongAccessUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> AdminSongResponse:
    """Add accounts to the tester list and return the updated song.

    Fully idempotent: ids already in the list are skipped, and an empty
    ``user_ids`` is a no-op that answers the current payload. An unknown id
    rejects the **whole** request with 404 ``Unknown user ids: ...`` and nothing
    is written, so a typo cannot half-apply a batch.

    The effect is immediate: a published song with a non-empty list stops being
    public and starts being visible to exactly the listed accounts
    (``status = "test"``). The returned ``access_users`` / ``access_count`` /
    ``status`` reflect the stored state.
    """
    song = db.get(Song, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")
    add_song_access(db, song, payload.user_ids)
    db.refresh(song)
    files_by_role = load_active_files_by_song(db, [song.id]).get(song.id, {})
    return _admin_song_response(
        song,
        files_by_role,
        access_count=song_access_counts(db, [song.id]).get(song.id, 0),
        access_users=song_access_users(db, song.id),
    )


@router.delete(
    "/{song_id}/access/{user_id}",
    response_model=AdminSongResponse,
    summary="Revoke access to a test song",
)
def remove_song_access_route(
    song_id: UUID,
    user_id: UUID,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> AdminSongResponse:
    """Remove one account from the tester list and return the updated song.

    A user who is not listed -> 404 ``User is not in the song access list``.
    Removing the last tester turns the song back into a public one
    (``status = "published"``) while it stays published.
    """
    song = db.get(Song, song_id)
    if song is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Song not found")
    remove_song_access(db, song, user_id)
    db.refresh(song)
    files_by_role = load_active_files_by_song(db, [song.id]).get(song.id, {})
    return _admin_song_response(
        song,
        files_by_role,
        access_count=song_access_counts(db, [song.id]).get(song.id, 0),
        access_users=song_access_users(db, song.id),
    )