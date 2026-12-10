"""Chart storage helpers: import, MIDI seeding and MIDI regeneration.

The chart (``ffchart``) is the source of truth for tabs, techniques and
scoring; the MIDI file stays the audio backing. This module is the only place
that converts between the two, so the editor, the Guitar Pro importer and the
MIDI seeder all agree.

Design notes
------------
* ``string`` is 0 = high E .. 5 = low E, matching ``tuning[0]``. The desktop
  client converts to ``TabNote::stringIndex`` (0 = low E) when it builds the
  tablature.
* A dead note keeps its written fret so the tablature has a position for X, and
  it is **never** a scoring target (see ``docs/TAB_NOTATION.md``). The MIDI
  render still contains it (velocity 1, the existing client marker) because
  the backing must sound like the record.
* Regenerating the MIDI from the chart replaces the active ``role="midi"``
  file, exactly like an upload does: the previous version stays archived.
"""
from __future__ import annotations

import hashlib
import uuid
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models.song import Song, SongFile
from app.models.song_chart import SongChart
from app.schemas.song_chart import (
    CHART_TECHNIQUES,
    DEFAULT_TUNING,
    MAX_FRET,
    STRING_COUNT,
    ChartDocument,
)
from app.services.guitar_pro import (
    GuitarProDocument,
    GuitarProNote,
    render_midi,
)
from app.services.song_assets import deactivate_role_files

#: The chart source of an imported Guitar Pro file.
SOURCE_GUITAR_PRO = "guitar_pro"
#: The chart source of a MIDI seed (auto string/fret mapping, no techniques).
SOURCE_MIDI = "midi"
#: The chart source after an editor save.
SOURCE_MANUAL = "manual"

#: Short player-facing names for the tunings the importer can recognise.
#: Ordered exactly like the chart (high E first).
TUNING_LABELS: tuple[tuple[tuple[int, ...], str], ...] = (
    ((64, 59, 55, 50, 45, 40), "Standard"),
    ((64, 59, 55, 50, 45, 38), "Drop D"),
    ((63, 58, 54, 49, 44, 39), "Eb Standard"),
    ((62, 57, 53, 48, 43, 38), "D Standard"),
    ((62, 57, 55, 50, 45, 38), "DADGAD"),
    ((62, 59, 55, 50, 43, 38), "Open G"),
    ((62, 57, 54, 50, 45, 38), "Open D"),
    ((64, 59, 56, 52, 47, 40), "Open E"),
)


def tuning_label(tuning) -> str:
    """Short label of a chart tuning (high E first), max 64 characters.

    Known presets get their name; anything else is the six note names in
    playing order (high string first), which is what the editor badge shows
    too. The capo is deliberately not part of the label.
    """
    try:
        values = tuple(int(value) for value in (tuning or ()))
    except (TypeError, ValueError):
        return "Standard"

    for preset, label in TUNING_LABELS:
        if values == preset:
            return label

    names = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
    note_names = [names[int(value) % 12] for value in values if 0 <= int(value) <= 127]
    if not note_names:
        return "Standard"
    return " ".join(note_names)[:64]


def apply_recommended_tuning(song: Song, chart: dict) -> bool:
    """Fill ``songs.recommended_tuning`` from an imported chart when empty.

    A value the administrator already wrote is never overwritten. Returns
    ``True`` when the field was filled.
    """
    if (song.recommended_tuning or "").strip():
        return False
    label = tuning_label(chart.get("tuning"))
    if not label:
        return False
    song.recommended_tuning = label
    return True


class ChartError(ValueError):
    """Admin-facing chart problem that maps to 422."""


def _place_pitch(
    midi_note: int,
    tuning: list[int],
    capo: int,
    used_strings: set[int] | None = None,
) -> tuple[int, int]:
    """Deterministic string/fret for a pitch on a six-string guitar.

    Chooses the lowest playable fret (open strings first), preferring a string
    that the current chord does not use yet. When no position fits, the note
    is moved by whole octaves and finally clamped, so a seed never loses a note.
    """
    used = used_strings or set()

    def candidates(pitch: int) -> list[tuple[int, int]]:
        result = []
        for string in range(STRING_COUNT):
            fret = pitch - tuning[string] - capo
            if 0 <= fret <= MAX_FRET:
                result.append((string, fret))
        return result

    for octave in (0, -12, 12, -24, 24, -36, 36, -48, 48):
        pitch = midi_note + octave
        if not 0 <= pitch <= 127:
            continue
        found = candidates(pitch)
        if not found:
            continue
        found.sort(key=lambda item: (item[0] in used, item[1], item[0]))
        return found[0]

    # Last resort: the closest string, fret clamped into the neck.
    best = min(
        range(STRING_COUNT),
        key=lambda string: abs((midi_note - tuning[string] - capo)),
    )
    fret = max(0, min(MAX_FRET, midi_note - tuning[best] - capo))
    return best, fret


def _normalise_tuning(tuning: list[int] | tuple[int, ...] | None) -> list[int]:
    if tuning is None or len(tuning) != STRING_COUNT:
        return list(DEFAULT_TUNING)
    try:
        values = [int(value) for value in tuning]
    except (TypeError, ValueError):
        return list(DEFAULT_TUNING)
    if any(not 0 <= value <= 127 for value in values):
        return list(DEFAULT_TUNING)
    return values


def chart_from_document(document: GuitarProDocument, *, source: str) -> dict:
    """Build a validated chart document from a parsed Guitar Pro file."""
    tuning = _normalise_tuning(document.tuning)
    capo = max(0, min(12, int(document.capo or 0)))

    notes: list[dict] = []
    for index, note in enumerate(document.notes):
        string = note.string
        fret = note.fret
        if string is None or fret is None or not 0 <= int(fret) <= MAX_FRET:
            string, fret = _place_pitch(int(note.midi_note), tuning, capo)
        string = max(0, min(STRING_COUNT - 1, int(string)))
        fret = max(0, min(MAX_FRET, int(fret)))

        technique = note.technique if note.technique in CHART_TECHNIQUES else "none"
        if note.muted:
            technique = "dead"

        notes.append(
            {
                "id": f"n{index + 1}",
                "string": string,
                "fret": fret,
                "start_beat": max(0.0, float(note.start_beat)),
                "duration_beats": max(0.01, float(note.duration_beats)),
                "velocity": max(1, min(127, int(note.velocity or 90))),
                "technique": technique,
                "slide_direction": (
                    note.slide_direction
                    if technique == "slide"
                    and note.slide_direction in {"up", "down"}
                    else None
                ),
                "slide_target_fret": (
                    int(note.slide_target_fret)
                    if technique == "slide"
                    and note.slide_target_fret is not None
                    and 0 <= int(note.slide_target_fret) <= MAX_FRET
                    else None
                ),
                "bend_semitones": max(0.0, float(note.bend_semitones or 0.0)),
                "bend_reach_beats": max(0.0, float(note.bend_reach_beats or 0.0)),
                "effects": list(note.effects or []),
                "dead": bool(note.muted),
                # A tie head is written like the note it continues (same fret,
                # same position) and is not a scoring target.
                "tied": bool(note.tied),
            }
        )

    payload = {
        "format": "ffchart",
        "revision": 0,
        "source": source,
        "tuning": tuning,
        "capo": capo,
        "tempo": float(document.bpm or 120.0),
        "time_signature": [
            int(document.time_signature[0]),
            int(document.time_signature[1]),
        ],
        "tempo_changes": [
            {"beat": max(0.0, float(beat)), "bpm": float(bpm)}
            for beat, bpm in document.tempo_changes
        ],
        "time_signature_changes": [
            {
                "beat": max(0.0, float(beat)),
                "numerator": int(numerator),
                "denominator": int(denominator),
            }
            for beat, numerator, denominator in document.time_signature_changes
        ],
        "notes": notes,
    }
    return ChartDocument.model_validate(payload).model_dump()


def chart_from_midi(
    parsed: dict,
    *,
    bpm: float,
    numerator: int = 4,
    denominator: int = 4,
) -> dict:
    """Seed a chart from a parsed MIDI file.

    Every MIDI note becomes a chart note with a deterministic position: the
    lowest playable fret, and a distinct string for notes that share a start
    tick where possible. Techniques start as ``none`` — the editor adds them.
    Nothing is dropped: a note outside the selected neck is moved by octaves
    and, if that still fails, clamped.
    """
    ticks_per_beat = int(parsed.get("ticks_per_beat") or 0) or 480
    tuning = list(DEFAULT_TUNING)

    groups: dict[int, list[dict]] = defaultdict(list)
    for note in parsed.get("notes", []):
        groups[int(note["start_tick"])].append(note)

    chart_notes: list[dict] = []
    index = 0
    for start_tick in sorted(groups):
        used: set[int] = set()
        # Highest pitch takes the highest string: a chord keeps its voicing.
        for note in sorted(
            groups[start_tick], key=lambda item: int(item["midi_note"]), reverse=True
        ):
            midi_note = int(note["midi_note"])
            string, fret = _place_pitch(midi_note, tuning, 0, used)
            used.add(string)

            end_tick = max(int(note["end_tick"]), start_tick + 1)
            duration_beats = (end_tick - start_tick) / float(ticks_per_beat)
            index += 1
            chart_notes.append(
                {
                    "id": f"n{index}",
                    "string": string,
                    "fret": fret,
                    "start_beat": round(start_tick / float(ticks_per_beat), 6),
                    "duration_beats": round(max(0.01, duration_beats), 6),
                    "velocity": max(1, min(127, int(note.get("velocity") or 90))),
                    "technique": "none",
                    "dead": False,
                }
            )

    tempo_changes = [
        {
            "beat": round(int(change["tick"]) / float(ticks_per_beat), 6),
            "bpm": float(change["bpm"]),
        }
        for change in parsed.get("tempo_changes", [])
        if float(change.get("bpm") or 0.0) > 0.0
    ]

    payload = {
        "format": "ffchart",
        "revision": 0,
        "source": SOURCE_MIDI,
        "tuning": tuning,
        "capo": 0,
        "tempo": float(bpm or 120.0),
        "time_signature": [int(numerator), int(denominator)],
        "tempo_changes": tempo_changes,
        "time_signature_changes": [
            {
                "beat": 0.0,
                "numerator": int(numerator),
                "denominator": int(denominator),
            }
        ],
        "notes": chart_notes,
    }
    return ChartDocument.model_validate(payload).model_dump()


def chart_to_document(chart: dict) -> GuitarProDocument:
    """Turn a stored chart back into the Guitar Pro document shape.

    The MIDI renderer only understands this shape, and reusing it keeps the
    dead-note marker, the bend curve and the slide ramp identical between an
    imported file and an edited chart.
    """
    document = GuitarProDocument()
    document.bpm = float(chart.get("tempo") or 120.0)
    document.total_beats = max(0.0, float(chart.get("total_beats") or 0.0))
    tuning = _normalise_tuning(chart.get("tuning"))
    capo = max(0, min(12, int(chart.get("capo") or 0)))
    document.tuning = tuning
    document.capo = capo

    signature = chart.get("time_signature") or [4, 4]
    document.time_signature = (int(signature[0]), int(signature[1]))
    document.tempo_changes = [
        (float(change["beat"]), float(change["bpm"]))
        for change in chart.get("tempo_changes", [])
    ]
    document.time_signature_changes = [
        (
            float(change["beat"]),
            int(change["numerator"]),
            int(change["denominator"]),
        )
        for change in chart.get("time_signature_changes", [])
    ]

    for note in chart.get("notes", []):
        string = max(0, min(STRING_COUNT - 1, int(note["string"])))
        fret = max(0, min(MAX_FRET, int(note["fret"])))
        midi_note = max(0, min(127, tuning[string] + fret + capo))
        technique = note.get("technique") or "none"
        dead = bool(note.get("dead")) or technique == "dead"

        converted = GuitarProNote(
            start_beat=float(note["start_beat"]),
            duration_beats=max(0.01, float(note["duration_beats"])),
            midi_note=midi_note,
            muted=dead,
            velocity=int(note.get("velocity") or 90),
            string=string,
            fret=fret,
            technique="dead" if dead else technique,
            slide_direction=note.get("slide_direction"),
            slide_target_fret=note.get("slide_target_fret"),
            effects=list(note.get("effects") or []),
            tied=bool(note.get("tied")),
        )
        converted.bend_semitones = float(note.get("bend_semitones") or 0.0)
        converted.bend_reach_beats = float(note.get("bend_reach_beats") or 0.0)

        if technique == "slide" and not dead:
            target_fret = note.get("slide_target_fret")
            if target_fret is not None and int(target_fret) != fret:
                converted.slide_semitones = float(int(target_fret) - fret)
                converted.slide_reach_beats = max(
                    0.05, float(note["duration_beats"])
                )
            else:
                # Open-ended slide: a short two-semitone scoop in the written
                # direction, so the audio hints the gesture even without a
                # destination note.
                converted.slide_semitones = (
                    -2.0 if note.get("slide_direction") == "down" else 2.0
                )
                converted.slide_reach_beats = max(
                    0.05, float(note["duration_beats"]) * 0.5
                )

        document.notes.append(converted)

    document.notes.sort(key=lambda item: (item.start_beat, item.midi_note))
    return document


def chart_to_midi(chart: dict) -> bytes:
    """Regenerate the Standard MIDI backing of a chart."""
    return render_midi(chart_to_document(chart))


def load_chart(db: Session, song_id) -> SongChart | None:
    return db.scalar(select(SongChart).where(SongChart.song_id == song_id))


def _write_midi_file(song_id, data: bytes) -> tuple[str, str]:
    """Store generated MIDI bytes and return ``(object_key, sha256)``."""
    file_id = uuid.uuid4()
    relative_key = f"{song_id}/{file_id}.mid"
    storage_root = settings.song_files_dir.resolve()
    target = (storage_root / relative_key).resolve()
    if not target.is_relative_to(storage_root):
        raise ChartError("Invalid storage path for the generated MIDI")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as destination:
        destination.write(data)
    return relative_key, hashlib.sha256(data).hexdigest()


def replace_song_midi(db: Session, song: Song, data: bytes) -> SongFile:
    """Store a regenerated MIDI as the active ``role="midi"`` file.

    Mirrors the upload route: the previous active version stays archived and
    downloadable, the new one becomes the only active MIDI. Does **not**
    commit or bump ``Song.version`` — the caller does both in its transaction.
    """
    object_key, sha256 = _write_midi_file(song.id, data)
    record = SongFile(
        id=uuid.uuid4(),
        song_id=song.id,
        role="midi",
        object_key=object_key,
        content_type="audio/midi",
        size_bytes=len(data),
        sha256=sha256,
        is_active=True,
    )
    deactivate_role_files(db, song.id, "midi", keep_file_id=record.id)
    db.add(record)
    return record


def store_chart(
    db: Session,
    song: Song,
    chart: dict,
    *,
    source: str,
    regenerate_midi: bool = True,
    bump_song_version: bool = True,
) -> SongChart:
    """Persist a validated chart and (optionally) its MIDI backing.

    Bumps the chart revision and, unless the caller already did it,
    ``Song.version`` once, in the caller's transaction. The chart document's
    own ``revision``/``source`` fields are kept in sync with the row so a
    client that reads either is right.
    """
    record = load_chart(db, song.id)
    revision = (record.revision if record is not None else 0) + 1

    document = ChartDocument.model_validate({**chart, "revision": revision, "source": source})
    payload = document.model_dump()

    if regenerate_midi:
        replace_song_midi(db, song, chart_to_midi(payload))

    if record is None:
        record = SongChart(song_id=song.id, revision=revision, source=source, data=payload)
        db.add(record)
    else:
        record.revision = revision
        record.source = source
        record.data = payload

    if bump_song_version:
        song.version += 1
    return record
