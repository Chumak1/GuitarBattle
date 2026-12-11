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


def _midi_position(
    midi_note: int,
    tuning: list[int],
    used_strings: set[int] | None = None,
) -> tuple[int, int]:
    """String/fret of a pitch for a MIDI seed (``TabMapper::midiNoteToPosition``).

    Strings are scanned from the highest (chart string 0) to the lowest and the
    first one whose ``fret = pitch - open`` is inside the neck wins, i.e. the
    *thinnest playable string*. A chord skips a string it already sounds on. A
    pitch that fits nowhere keeps the high string with the fret clamped, so a
    seed never loses a note. This is the client's starting position; the full
    fingering is optimised by :func:`_seed_positions`.
    """
    used = used_strings or set()
    playable: list[tuple[int, int]] = []
    for string, open_note in enumerate(tuning):
        fret = midi_note - open_note
        if 0 <= fret <= MAX_FRET:
            playable.append((string, fret))
    if playable:
        preferred = [item for item in playable if item[0] not in used]
        return (preferred or playable)[0]
    fret = max(0, min(MAX_FRET, midi_note - tuning[0]))
    return 0, fret


#: The client's comfortable fret range: notes above it are only placed there
#: when no lower position exists (``MidiParser::fitChartToTuning``).
_SEED_COMFORT_FRET = 15
#: The fingering optimiser is quadratic; longer files keep the simple mapping.
_MAX_FINGERED_NOTES = 4000


def _seed_positions(
    pitches: list[int], tuning: list[int]
) -> list[tuple[int, int]]:
    """String/fret for each pitch of a MIDI seed, in the order given.

    Port of the desktop client's ``MidiParser::fitChartToTuning``: every pitch
    gets a candidate position on every string (fret within the comfortable
    range first, the full neck as a fallback), and a Viterbi pass over the whole
    phrase minimises the hand movement, so a high melody is not written as one
    long run up the thin string. The cost model is the client's: hand shift is
    the largest term, a string change adds a little, frets above 12 are
    penalised and repeating a finger is discouraged.
    """
    if not pitches:
        return []
    simple = [_midi_position(pitch, tuning) for pitch in pitches]
    if len(pitches) > _MAX_FINGERED_NOTES:
        return simple

    def candidates(pitch: int, initial_string: int):
        def build(max_fret: int):
            found = []
            for string, open_note in enumerate(tuning):
                fret = pitch - open_note
                if fret < 0 or fret > max_fret:
                    continue
                penalty = max(0, fret - 12) * 18 + (0 if string == initial_string else 3)
                if fret == 0:
                    found.append((string, 0, 1, 0, penalty))
                    continue
                for hand in range(max(1, fret - 3), fret + 1):
                    found.append((string, fret, hand, fret - hand + 1, penalty))
            return found

        found = build(min(_SEED_COMFORT_FRET, MAX_FRET))
        if not found:
            found = build(MAX_FRET)
        if not found:
            fret = max(0, min(MAX_FRET, pitch - tuning[0]))
            found = [(0, fret, 1, 0, 0)]
        return found

    columns = [
        candidates(pitch, simple[index][0]) for index, pitch in enumerate(pitches)
    ]

    impossible = 1_000_000_000
    costs: list[list[int]] = []
    previous: list[list[int]] = []
    for index, column in enumerate(columns):
        current_costs = [impossible] * len(column)
        current_previous = [-1] * len(column)
        for current_index, current in enumerate(column):
            if index == 0:
                current_costs[current_index] = current[4]
                continue
            for previous_index, prior in enumerate(columns[index - 1]):
                if costs[index - 1][previous_index] >= impossible:
                    continue
                hand_shift = abs(current[2] - prior[2])
                string_shift = abs(current[0] - prior[0])
                cost = hand_shift * 24 + string_shift * 2 + current[4]
                if hand_shift > 1:
                    cost += 30 + hand_shift * 12
                if (
                    current[0] != prior[0]
                    and current[1] == prior[1]
                    and current[3] != 0
                    and current[3] == prior[3]
                ):
                    cost += 14
                if prior[3] != 0 and current[3] != 0 and prior[3] == current[3]:
                    cost += 13
                    if prior[0] != current[0]:
                        cost += 9
                    if prior[0] == current[0] and prior[1] != current[1] and hand_shift == 0:
                        cost += 5
                if (
                    prior[3] != 0
                    and current[3] != 0
                    and prior[3] != current[3]
                    and hand_shift <= 1
                ):
                    cost -= 2
                if prior[3] == 4 and current[3] in (1, 2) and hand_shift <= 1:
                    cost -= 4
                total = costs[index - 1][previous_index] + cost
                if total < current_costs[current_index]:
                    current_costs[current_index] = total
                    current_previous[current_index] = previous_index
        costs.append(current_costs)
        previous.append(current_previous)

    best = min(range(len(costs[-1])), key=lambda item: costs[-1][item])
    chosen: list[tuple[int, int]] = [(0, 0)] * len(pitches)
    for index in range(len(pitches) - 1, -1, -1):
        selected = columns[index][best]
        chosen[index] = (selected[0], selected[1])
        if index > 0:
            prior = previous[index][best]
            best = prior if prior >= 0 else 0
    return chosen


def _distinct_chord_positions(
    positions: list[tuple[int, int]],
    pitches: list[int],
    starts: list[float],
    tuning: list[int],
) -> list[tuple[int, int]]:
    """Give notes that start together different strings, like a real chord.

    The fingering pass treats the file as one line; a chord (two notes on one
    beat) must not end up on the same string. The move keeps the pitch: the
    note takes the nearest playable string the chord does not use yet.
    """
    result = list(positions)
    groups: dict[float, list[int]] = {}
    for index, start in enumerate(starts):
        groups.setdefault(round(start, 6), []).append(index)
    for indexes in groups.values():
        if len(indexes) < 2:
            continue
        used = {result[index][0] for index in indexes}
        seen: set[int] = set()
        for index in indexes:
            string, fret = result[index]
            if string not in seen:
                seen.add(string)
                continue
            options = []
            for candidate_string, open_note in enumerate(tuning):
                if candidate_string in used:
                    continue
                candidate_fret = pitches[index] - open_note
                if 0 <= candidate_fret <= MAX_FRET:
                    options.append((candidate_string, candidate_fret))
            if not options:
                seen.add(string)
                continue
            options.sort(key=lambda item: (abs(item[1] - fret), item[0]))
            string, fret = options[0]
            used.add(string)
            seen.add(string)
            result[index] = (string, fret)
    return result


def midi_chart_is_unplaced(chart: dict) -> bool:
    """A MIDI-seeded chart whose every note sits on the high string.

    Old seeds wrote ``string = 0`` for the whole file; such a chart is repaired
    on read (see :func:`reposition_midi_chart`) so the editor stops drawing the
    song on one row.
    """
    notes = chart.get("notes") or []
    return bool(notes) and all(int(note.get("string") or 0) == 0 for note in notes)


def reposition_midi_chart(chart: dict) -> dict:
    """Recompute string/fret of a MIDI-seeded chart from its sounding pitches.

    The stored ``tuning[string] + fret`` is the pitch the seed used, so the
    positions can be rebuilt without the original MIDI, with the same fingering
    the seed and the client use.
    """
    tuning = _normalise_tuning(chart.get("tuning"))
    capo = max(0, min(12, int(chart.get("capo") or 0)))
    # Highest pitch first inside a chord, so the voicing keeps its top note.
    ordered = sorted(
        chart.get("notes") or [],
        key=lambda note: (
            float(note.get("start_beat") or 0.0),
            -int(note.get("fret") or 0),
        ),
    )
    pitches = [
        tuning[int(note.get("string") or 0)] + int(note.get("fret") or 0) + capo
        for note in ordered
    ]
    starts = [float(note.get("start_beat") or 0.0) for note in ordered]
    positions = _distinct_chord_positions(
        _seed_positions(pitches, tuning), pitches, starts, tuning
    )
    notes = [
        {**note, "string": string, "fret": fret}
        for note, (string, fret) in zip(ordered, positions)
    ]
    # Keep the original order (the chart document sorts by start/string itself).
    return {**chart, "notes": notes}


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
    This is the GP fallback (a written position is missing); a MIDI seed uses
    :func:`_midi_position`, which mirrors the client's pitch mapping.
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
                "bend_release_semitones": max(
                    0.0, float(note.bend_release_semitones or 0.0)
                ),
                "bend_release_beats": max(
                    0.0, float(note.bend_release_beats or 0.0)
                ),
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


def repair_stored_midi_chart(db: Session, song: Song, record: SongChart) -> SongChart:
    """Re-finger an old all-on-one-string MIDI chart once, on first read.

    A chart seeded before the pitch mapping exists has every note on the high
    string; the client then ignores the stored strings and falls back to a
    single row.  The positions are rebuilt from the stored pitches with the same
    fingering the seed uses and stored once, so every reader (admin editor and
    the client) sees the repaired chart.  A chart that is already spread, or a
    Guitar Pro chart, is returned untouched — the write is idempotent.
    """
    if record.source != SOURCE_MIDI or not midi_chart_is_unplaced(record.data):
        return record
    repaired = reposition_midi_chart(record.data)
    if (repaired.get("notes") or []) == (record.data.get("notes") or []):
        return record
    try:
        updated = store_chart(db, song, repaired, source=SOURCE_MIDI)
        db.commit()
    except OSError:
        # A read must not fail because the regenerated MIDI cannot be written;
        # the stored chart is still served and the next read retries.
        db.rollback()
        return record
    db.refresh(updated)
    db.refresh(song)
    return updated


def chart_from_midi(
    parsed: dict,
    *,
    bpm: float,
    numerator: int = 4,
    denominator: int = 4,
) -> dict:
    """Seed a chart from a parsed MIDI file.

    Every MIDI note becomes a chart note. The string and fret come from the
    sounding pitch on the standard tuning with the client's fingering: the
    thinnest playable string is the starting position (``C4`` becomes the B
    string, fret 1) and a hand-position pass over the whole phrase keeps the
    melody in one comfortable area instead of one long run up the high string.
    Notes that share a start tick get distinct strings. Techniques start as
    ``none`` — the editor adds them. Nothing is dropped: a pitch outside the
    neck keeps the high string with the fret clamped.
    """
    ticks_per_beat = int(parsed.get("ticks_per_beat") or 0) or 480
    tuning = list(DEFAULT_TUNING)

    # In reading order: start tick, highest pitch first inside a chord.
    ordered: list[tuple[int, dict]] = []
    for note in parsed.get("notes", []):
        ordered.append((int(note["start_tick"]), note))
    ordered.sort(key=lambda item: (item[0], -int(item[1]["midi_note"])))

    pitches = [int(note["midi_note"]) for _, note in ordered]
    starts = [tick / float(ticks_per_beat) for tick, _ in ordered]
    positions = _distinct_chord_positions(
        _seed_positions(pitches, tuning), pitches, starts, tuning
    )

    chart_notes: list[dict] = []
    for index, ((start_tick, note), (string, fret)) in enumerate(
        zip(ordered, positions), start=1
    ):
        end_tick = max(int(note["end_tick"]), start_tick + 1)
        duration_beats = (end_tick - start_tick) / float(ticks_per_beat)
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
        converted.bend_release_semitones = float(
            note.get("bend_release_semitones") or 0.0
        )
        converted.bend_release_beats = float(note.get("bend_release_beats") or 0.0)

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
