"""Shared song-asset helpers.

The public and admin APIs must agree on which files make a song playable and
which files make it fully publishable.  Keep the role lists and the readiness
calculation in one place so a new role cannot be added to only one endpoint.

Only files with ``is_active = TRUE`` are published.  ``song_files`` keeps every
upload as a version history; exactly one file per ``(song_id, role)`` is active
at a time and the admin panel can switch the active version.

Each song has an ``audio_mode`` (migration ``0041``):

* ``stems`` - the four instrument tracks (drums, bass, guitar, others) are the
  gameplay audio; this is the default and keeps every older song unchanged.
* ``instrumental`` - a single full-mix MP3 (``role = "instrumental"``) replaces
  the four stems. The administrator chooses the mode; nothing is inferred.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models.song import SongFile
from app.schemas.songs import SongReadinessResponse

#: Order is part of the API: clients and admins see stems in this order.
AUDIO_STEM_ROLES = ("drums", "bass", "guitar", "others")
#: Single full-mix MP3 used instead of the four stems (``audio_mode``).
INSTRUMENTAL_ROLE = "instrumental"
#: Every gameplay audio role the admin may upload/replace/delete.
AUDIO_ROLES = (*AUDIO_STEM_ROLES, INSTRUMENTAL_ROLE)
#: Roles listed in the public/admin song payload, in display order.
ASSET_ROLES = ("midi", *AUDIO_STEM_ROLES, INSTRUMENTAL_ROLE)
#: Optional per-song preview (the full mix). It lives in ``song_files`` like a
#: stem, but is deliberately outside ``ASSET_ROLES``: it never counts towards
#: readiness, publish requirements, scoring or the asset version list.
PREVIEW_ROLE = "preview"
#: Roles whose files are downloadable from the public song download route.
PUBLIC_DOWNLOAD_ROLES = (*ASSET_ROLES, PREVIEW_ROLE)

#: Accepted values of ``songs.audio_mode``.
AUDIO_MODE_STEMS = "stems"
AUDIO_MODE_INSTRUMENTAL = "instrumental"
AUDIO_MODES = (AUDIO_MODE_STEMS, AUDIO_MODE_INSTRUMENTAL)


def required_audio_roles(audio_mode: str | None) -> tuple[str, ...]:
    """Audio roles a publishable song of ``audio_mode`` must have."""
    return (
        (INSTRUMENTAL_ROLE,)
        if (audio_mode or AUDIO_MODE_STEMS) == AUDIO_MODE_INSTRUMENTAL
        else AUDIO_STEM_ROLES
    )


def load_active_files_by_song(
    db: Session,
    song_ids: Iterable[UUID],
) -> dict[UUID, dict[str, SongFile]]:
    """Load the active file for every role of the given songs in one query."""
    ids = list(dict.fromkeys(song_ids))
    if not ids:
        return {}

    rows = db.scalars(
        select(SongFile)
        .where(SongFile.song_id.in_(ids), SongFile.is_active.is_(True))
        .order_by(
            SongFile.song_id.asc(),
            SongFile.role.asc(),
            SongFile.created_at.desc(),
            SongFile.id.desc(),
        )
    ).all()

    grouped: dict[UUID, dict[str, SongFile]] = {song_id: {} for song_id in ids}
    for stored_file in rows:
        grouped[stored_file.song_id].setdefault(stored_file.role, stored_file)
    return grouped


def deactivate_role_files(
    db: Session,
    song_id: UUID,
    role: str,
    *,
    keep_file_id: UUID | None = None,
) -> None:
    """Archive the other versions of ``(song_id, role)`` in this transaction.

    ``keep_file_id`` is the version that must stay active (the newly uploaded
    file or the one selected in the admin panel).  Passing ``None`` archives
    every current version of the role, which is what an upload does before it
    inserts its own record.
    """
    statement = update(SongFile).where(
        SongFile.song_id == song_id,
        SongFile.role == role,
        SongFile.is_active.is_(True),
    )
    if keep_file_id is not None:
        statement = statement.where(SongFile.id != keep_file_id)
    db.execute(statement.values(is_active=False))


def build_readiness(
    files_by_role: Mapping[str, SongFile],
    audio_mode: str | None = None,
) -> SongReadinessResponse:
    """Describe what a song can do with the assets currently attached to it.

    * ``is_playable`` — the client has a MIDI file and can start a session.
    * ``is_complete`` / ``publish_ready`` — MIDI and **the audio required by
      ``audio_mode``** exist: the four stems for ``stems``, one ``instrumental``
      MP3 for ``instrumental``.
    * MIDI-only songs stay playable and are not treated as broken.
    * A missing file of the selected mode is named in ``missing_roles`` so the
      admin UI can tell the administrator exactly what to upload.
    """
    mode = audio_mode or AUDIO_MODE_STEMS
    required_audio = required_audio_roles(mode)
    required_roles = ("midi", *required_audio)

    available_roles = [role for role in required_roles if role in files_by_role]
    missing_roles = [role for role in required_roles if role not in files_by_role]
    has_midi = "midi" in files_by_role
    has_all_audio = all(role in files_by_role for role in required_audio)
    is_complete = has_midi and has_all_audio

    has_any_audio = any(role in files_by_role for role in required_audio)
    if not available_roles:
        state = "empty"
    elif is_complete:
        state = "complete"
    elif has_midi and not has_any_audio:
        state = "midi_only"
    else:
        state = "partial"

    return SongReadinessResponse(
        state=state,
        available_roles=available_roles,
        missing_roles=missing_roles,
        has_midi=has_midi,
        has_all_stems=has_all_audio,
        is_playable=has_midi,
        is_complete=is_complete,
        publish_ready=is_complete,
        audio_mode=mode,
    )
