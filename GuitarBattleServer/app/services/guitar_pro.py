"""Guitar Pro import.

The admin panel stores one active Standard MIDI file per song (``role=midi``).
This module turns a Guitar Pro file into that MIDI file:

* GP3/GP4/GP5 — parsed with :mod:`guitarpro` (PyGuitarPro, LGPL-3.0-only).
* GP7/GP8 (``.gp`` / ``.gp7``) — ZIP archive with ``Content/score.gpif`` (GPIF
  XML).  Only the parts needed for a playable chart are read: tempo, meter,
  notes, dead notes and bends.

Guitar Pro 6 (``.gpx``) is a proprietary ``BCFZ`` container, not a ZIP.  It is
deliberately rejected with a clear error instead of being guessed at; admins
should export the tab as ``.gp5`` or ``.gp``.

The generated MIDI is the source of truth.  The original Guitar Pro file is not
stored.  Only one melodic track is exported (the non-drum track with the most
notes), because the client mixes every MIDI track into one playable chart:
exporting a bass or a second guitar as backing would make the game demand notes
the player cannot see on the lead tablature.

Dead-note marker
----------------
A dead/muted note is written as a normal note-on with **velocity 1** at its
fretted pitch.  Velocity 1 is reserved by the client for exactly this purpose:
``MidiParser`` sets ``TabNote::isMuted`` and the tablature renders ``X`` while
scoring matches the note by timing only.  Every other note is clamped to
velocity >= 2 so a real Guitar Pro dynamic can never be mistaken for a dead
note.
"""
from __future__ import annotations

import io
import math
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

#: Extensions accepted by the admin upload route.
GUITAR_PRO_EXTENSIONS = frozenset({".gp3", ".gp4", ".gp5", ".gp", ".gp7"})
LEGACY_EXTENSIONS = frozenset({".gp3", ".gp4", ".gp5"})
#: Guitar Pro 6 files use a proprietary BCFZ archive. Parsing them is not
#: implemented; the error tells the admin what to do instead.
UNSUPPORTED_EXTENSIONS = frozenset({".gpx"})

MAX_GPIF_BYTES = 20 * 1024 * 1024
_TICKS_PER_BEAT = 960
#: The chart is a six-string tablature. GPIF stores up to seven (or four for a
#: bass); anything outside the six chart strings falls back to a pitch-based
#: placement.
_CHART_STRINGS = 6
#: Duration of a placeholder beat slot (``-1``) that carries no rhythm of its
#: own. One quarter note keeps the cursor moving; real files leave no gaps.
_DEFAULT_BEAT_BEATS = 1.0
#: GP5 stores one quarter note as 960 ticks (PyGuitarPro ``Duration.quarterTime``).
_GP5_QUARTER_TICKS = 960.0


class GuitarProError(ValueError):
    """Base class for admin-facing Guitar Pro import errors."""


class GuitarProUnsupportedFormat(GuitarProError):
    """The extension is known, but this importer cannot read the format."""


class GuitarProParseError(GuitarProError):
    """The file has the right extension but cannot be parsed."""


@dataclass
class GuitarProNote:
    start_beat: float
    duration_beats: float
    midi_note: int
    muted: bool = False
    bend_semitones: float = 0.0
    bend_reach_beats: float = 0.0
    #: Release of the bend back towards the written pitch, in semitones (0 =
    #: the bend is held) and when it completes, in beats from the note start.
    bend_release_semitones: float = 0.0
    bend_release_beats: float = 0.0
    velocity: int = 90
    #: Chart string, 0 = high E .. 5 = low E (Guitar Pro string 1 is high E).
    string: int | None = None
    #: Written fret. A dead note keeps its written position and only gets X.
    fret: int | None = None
    #: ``none``, ``hammer_on``, ``pull_off``, ``slide`` or ``dead``.
    technique: str = "none"
    slide_direction: str | None = None
    slide_target_fret: int | None = None
    #: Pitch ramp of a slide for the MIDI render, in semitones (may be
    #: negative). Kept separate from the bend so a note can never render both.
    slide_semitones: float = 0.0
    slide_reach_beats: float = 0.0
    #: Raw import markers, resolved by :func:`_resolve_techniques` once the
    #: whole track is known: Guitar Pro writes the HammerPull flag on one of
    #: the two notes (the encoding differs between GP5 and GPIF) and a slide
    #: type without the destination fret.
    raw_hammer_origin: bool = False
    raw_hammer_destination: bool = False
    raw_slides: list[str] = field(default_factory=list)
    #: Additive combined effects (vibrato, palm mute, ...) from the file.
    effects: list[str] = field(default_factory=list)
    #: Tie continuation (Guitar Pro ``NoteType.tie`` / ``<Tie destination>``).
    #: The note is kept with its own written start, duration, string, fret and
    #: velocity — Guitar Pro prints the same fret again with a tie arc — but it
    #: is not a new attack: the chart stores the flag, the client draws the arc
    #: and leaves the note out of scoring.
    tied: bool = False


@dataclass
class GuitarProDocument:
    bpm: float = 120.0
    time_signature: tuple[int, int] = (4, 4)
    time_signature_changes: list[tuple[float, int, int]] = field(default_factory=list)
    tempo_changes: list[tuple[float, float]] = field(default_factory=list)
    notes: list[GuitarProNote] = field(default_factory=list)
    #: Open strings of the imported track, high E first (chart order). Empty
    #: when the file does not describe one; the chart then uses standard.
    tuning: list[int] = field(default_factory=list)
    capo: int = 0
    #: Song length in beats (outro included). 0 = derive from the notes.
    total_beats: float = 0.0


def is_guitar_pro_filename(filename: str) -> bool:
    return Path(filename or "").suffix.lower() in (
        GUITAR_PRO_EXTENSIONS | UNSUPPORTED_EXTENSIONS
    )


def parse_guitar_pro_document(
    data: bytes,
    filename: str,
    *,
    fallback_bpm: float | None = None,
) -> GuitarProDocument:
    """Parse a Guitar Pro file into the intermediate document.

    The same document feeds the MIDI renderer and the chart importer, so the
    tablature, the techniques and the audio backing can never disagree.
    """
    suffix = Path(filename or "").suffix.lower()
    if suffix in UNSUPPORTED_EXTENSIONS:
        raise GuitarProUnsupportedFormat(
            "Guitar Pro 6 (.gpx) files are not supported. "
            "Export the tab as .gp5 or .gp (Guitar Pro 7 or newer) and upload it again."
        )
    if suffix not in GUITAR_PRO_EXTENSIONS:
        raise GuitarProUnsupportedFormat(
            "Only .gp3, .gp4, .gp5, .gp and .gp7 Guitar Pro files are accepted"
        )

    if suffix in LEGACY_EXTENSIONS:
        document = _parse_legacy_guitar_pro(data)
    else:
        document = _parse_gpif_zip(data)

    if document.time_signature_changes and document.time_signature_changes[0][0] > 0.0:
        document.time_signature_changes.insert(0, (0.0, *document.time_signature))
    elif not document.time_signature_changes:
        document.time_signature_changes = [(0.0, *document.time_signature)]

    if not document.notes:
        raise GuitarProParseError("Guitar Pro file contains no playable notes")

    if fallback_bpm is not None and not _valid_bpm(document.bpm):
        document.bpm = float(fallback_bpm)
    if not _valid_bpm(document.bpm):
        document.bpm = 120.0

    return document


def guitar_pro_to_midi(
    data: bytes,
    filename: str,
    *,
    fallback_bpm: float | None = None,
) -> bytes:
    """Convert Guitar Pro bytes into a Standard MIDI file.

    Raises :class:`GuitarProUnsupportedFormat` for known but unsupported
    formats (``.gpx``) and :class:`GuitarProParseError` for broken or empty
    files.  The caller maps them to 415 and 422 respectively.
    """
    document = parse_guitar_pro_document(data, filename, fallback_bpm=fallback_bpm)
    return _build_midi(document)


def render_midi(document: GuitarProDocument) -> bytes:
    """Render any :class:`GuitarProDocument` (including a chart) to MIDI."""
    return _build_midi(document)


# ---------------------------------------------------------------------------
# GP3/GP4/GP5 (PyGuitarPro)
# ---------------------------------------------------------------------------
def _parse_legacy_guitar_pro(data: bytes) -> GuitarProDocument:
    try:
        import guitarpro
    except ImportError as exc:  # pragma: no cover - deployment error
        raise GuitarProParseError(
            "Guitar Pro support is not installed on the server"
        ) from exc

    try:
        song = guitarpro.parse(io.BytesIO(data))
    except Exception as exc:
        raise GuitarProParseError(
            "Could not read the Guitar Pro 3/4/5 file; the file is damaged or not a Guitar Pro document"
        ) from exc

    document = GuitarProDocument()
    if _valid_bpm(getattr(song, "tempo", None)):
        document.bpm = float(song.tempo)

    measure_headers = list(getattr(song, "measureHeaders", []) or [])
    base_tick = float(
        measure_headers[0].start if measure_headers else 0
    )

    # Meter changes are read from the measure headers, which are shared by all
    # tracks; the first measure also supplies the document-level meter.
    for header in measure_headers:
        signature = getattr(header, "timeSignature", None)
        if signature is None:
            continue
        numerator = int(getattr(signature, "numerator", 4) or 4)
        denominator_value = getattr(getattr(signature, "denominator", None), "value", 4)
        denominator = int(denominator_value or 4)
        if numerator <= 0 or denominator <= 0:
            continue
        beat = max(0.0, (float(getattr(header, "start", 0)) - base_tick) / _GP5_QUARTER_TICKS)
        if not document.time_signature_changes:
            document.time_signature = (numerator, denominator)
            document.time_signature_changes.append((beat, numerator, denominator))
        elif (numerator, denominator) != document.time_signature_changes[-1][1:]:
            document.time_signature_changes.append((beat, numerator, denominator))

    track = _select_legacy_lead_track(song)
    if track is None:
        return document

    # Open strings in chart order: 0 = high E. ``track.strings`` already stores
    # the first (highest) string first; ``offset`` is Guitar Pro's capo/fret
    # offset of the track.
    open_strings = [
        int(getattr(string, "value", 0) or 0)
        for string in (getattr(track, "strings", []) or [])
    ]
    if len(open_strings) == 6:
        document.tuning = open_strings
    try:
        document.capo = max(0, min(12, int(getattr(track, "offset", 0) or 0)))
    except (TypeError, ValueError):
        document.capo = 0

    #: Notes per voice slot. GP5 lays the two voices of a measure over the same
    #: bar, so both are read and a note keeps its own absolute start; the voice
    #: only matters for the technique pass (a slide/H-P pair is within a voice).
    voice_notes: dict[int, list[GuitarProNote]] = {}
    for measure in getattr(track, "measures", []) or []:
        for voice_index, voice in enumerate(getattr(measure, "voices", []) or []):
            for beat in getattr(voice, "beats", []) or []:
                start_tick = getattr(beat, "start", None)
                duration = getattr(beat, "duration", None)
                if start_tick is None or duration is None:
                    continue
                duration_ticks = float(getattr(duration, "time", 0) or 0)
                if duration_ticks <= 0:
                    continue
                start_beat = max(
                    0.0,
                    (float(start_tick) - base_tick) / _GP5_QUARTER_TICKS,
                )
                duration_beats = duration_ticks / _GP5_QUARTER_TICKS

                for note in getattr(beat, "notes", []) or []:
                    parsed = _legacy_note_to_model(note, start_beat, duration_beats)
                    if parsed is not None:
                        voice_notes.setdefault(voice_index, []).append(parsed)

    for voice_index in sorted(voice_notes):
        document.notes.extend(voice_notes[voice_index])
    _resolve_techniques(document.notes)
    document.notes.sort(key=lambda note: (note.start_beat, note.midi_note))
    return document


def _select_legacy_lead_track(song):
    best = None
    best_count = 0
    for track in getattr(song, "tracks", []) or []:
        if getattr(track, "isPercussionTrack", False):
            continue
        count = _count_legacy_notes(track)
        if count > best_count:
            best = track
            best_count = count
    if best is not None:
        return best
    # A file with only percussion tracks is not playable as a guitar chart,
    # but returning the first track keeps the "no notes" error accurate.
    tracks = list(getattr(song, "tracks", []) or [])
    return tracks[0] if tracks else None


def _count_legacy_notes(track) -> int:
    count = 0
    for measure in getattr(track, "measures", []) or []:
        for voice in getattr(measure, "voices", []) or []:
            for beat in getattr(voice, "beats", []) or []:
                for note in getattr(beat, "notes", []) or []:
                    if _legacy_note_type_name(note) in {"normal", "dead"}:
                        count += 1
    return count


def _legacy_note_type_name(note) -> str:
    note_type = getattr(note, "type", None)
    return str(getattr(note_type, "name", note_type or "")).lower()


def _legacy_bend_curve(
    points: list, duration_beats: float
) -> tuple[float, float, float, float]:
    """Bend (peak, reach, release amount, release position) from GP3/4/5 points.

    Guitar Pro stores a bend as up to five ``(position, value)`` points: the
    position is 0..12 across the note, the value is in quarter tones (4 = two
    semitones). The peak is the highest value; the release is the *last* point
    after the peak that comes back down, so a bend that is played up and
    released back to the written pitch shows both curves. A bend that stays at
    the peak to the end has no release.
    """
    values = [float(getattr(point, "value", 0) or 0) for point in points]
    positions = [
        max(0.0, min(1.0, float(getattr(point, "position", 0) or 0) / 12.0))
        for point in points
    ]
    peak = max(values)
    if peak < 1.0:
        return 0.0, 0.0, 0.0, 0.0
    # Quarter tones -> semitones.
    semitones = peak / 2.0
    if values[0] >= 1.0:
        # Pre-bend: the string is already pulled at the attack.
        semitones = values[0] / 2.0
        reach = 0.0
        peak_index = 0
    else:
        reach = 0.0
        peak_index = 0
        for index, value in enumerate(values):
            if value >= peak:
                reach = duration_beats * positions[index]
                peak_index = index
                break
    release_semitones = 0.0
    release_beats = 0.0
    for index in range(peak_index + 1, len(values)):
        if values[index] < peak:
            release_semitones = (peak - values[index]) / 2.0
            release_beats = duration_beats * positions[index]
    if release_semitones <= 0.0 or release_beats <= reach:
        return semitones, max(0.0, reach), 0.0, 0.0
    return (
        semitones,
        max(0.0, reach),
        release_semitones,
        min(release_beats, duration_beats),
    )


def _legacy_note_to_model(note, start_beat, duration_beats) -> GuitarProNote | None:
    note_type = _legacy_note_type_name(note)
    if note_type not in {"normal", "dead", "tie"}:
        return None

    try:
        midi_note = int(note.realValue)
    except Exception:
        return None

    if not 0 <= midi_note <= 127:
        return None

    velocity = int(getattr(note, "velocity", 90) or 90)
    # ``note.string`` is 1-based with 1 = high E, the chart order is 0-based
    # with 0 = high E, so the value is used as-is after the shift.
    chart_string: int | None = None
    try:
        candidate = int(note.string) - 1
        if 0 <= candidate <= 5:
            chart_string = candidate
    except (TypeError, ValueError):
        chart_string = None
    try:
        fret: int | None = int(note.value)
    except (TypeError, ValueError):
        fret = None
    if fret is not None and not 0 <= fret <= 36:
        fret = None

    result = GuitarProNote(
        start_beat=start_beat,
        duration_beats=duration_beats,
        midi_note=midi_note,
        muted=note_type == "dead",
        velocity=velocity,
        string=chart_string,
        fret=fret,
        # A tie head is written out exactly like an attack (same fret, same
        # position) and only carries the flag: Guitar Pro prints the fret again
        # with a tie arc, and the client draws that arc and skips scoring.
        tied=note_type == "tie",
    )
    if result.muted:
        result.technique = "dead"

    effect = getattr(note, "effect", None)

    # Guitar Pro 5 stores the hammer/pull-off flag on one note of the pair and
    # the slide type per note. Both are resolved against the neighbouring note
    # of the same string once the whole track is read.
    hammer = bool(getattr(effect, "hammer", False)) if effect is not None else False
    if hammer:
        # GP5 writes the flag on the *target* note (the one Guitar Pro prints
        # the letter on). ``_resolve_techniques`` tolerates an origin-only
        # encoding as well.
        result.raw_hammer_destination = True

    slides = {
        str(getattr(slide, "name", slide)).lower()
        for slide in (getattr(effect, "slides", []) or [])
    } if effect is not None else set()
    slides.discard("none")
    if slides and not result.muted:
        result.raw_slides = sorted(slides)

    if not result.muted:
        bend = getattr(effect, "bend", None) if effect is not None else None
        if bend is not None:
            points = list(getattr(bend, "points", []) or [])
            if points:
                (
                    result.bend_semitones,
                    result.bend_reach_beats,
                    result.bend_release_semitones,
                    result.bend_release_beats,
                ) = _legacy_bend_curve(points, duration_beats)

    # Combined effects: a vibrato is one note with an effect, never several
    # note-ons. Ties are merged by the caller into the base note's duration.
    if effect is not None and not result.muted:
        if getattr(effect, "vibrato", False):
            result.effects.append("vibrato")
        if getattr(effect, "palmMute", False):
            result.effects.append("palm_mute")
        if getattr(effect, "letRing", False):
            result.effects.append("let_ring")
        if getattr(effect, "staccato", False):
            result.effects.append("staccato")
        if getattr(effect, "accentuatedNote", False):
            result.effects.append("accent")
        if getattr(effect, "heavyAccentuatedNote", False):
            result.effects.append("heavy_accent")
        if getattr(effect, "ghostNote", False):
            result.effects.append("ghost")

        harmonic = getattr(effect, "harmonic", None)
        if harmonic is not None:
            kind = type(harmonic).__name__.lower()
            if "pinch" in kind:
                result.effects.append("harmonic_pinch")
            elif "artificial" in kind or "tap" in kind:
                result.effects.append("harmonic_artificial")
            else:
                result.effects.append("harmonic_natural")

        if getattr(effect, "tremoloPicking", None) is not None:
            result.effects.append("tremolo")
        if getattr(effect, "trill", None) is not None:
            result.effects.append("trill")
        if getattr(effect, "grace", None) is not None:
            result.effects.append("grace")

    result.effects = sorted(set(result.effects))
    return result


# ---------------------------------------------------------------------------
# Technique resolution (shared by both parsers)
# ---------------------------------------------------------------------------
#: Slide names as normalised by the parsers (PyGuitarPro ``SlideType.name``
#: and the GPIF flag hints).  A marker either describes leaving the note
#: (``out*``/``shift*``) or arriving at it (``into*``); only the first kind
#: belongs to the note that carries the marker.
_SLIDE_UP_MARKERS = {"outupwards", "intofrombelow", "shift_up", "up"}
_SLIDE_DOWN_MARKERS = {"outdownwards", "intofromabove", "shift_down", "down"}
#: Markers that mean "slide into this note": the gesture belongs to the
#: previous note of the same string, which is the source, not the destination.
_INCOMING_SLIDE_MARKERS = {"intofrombelow", "intofromabove"}
#: Markers that mean "slide out of this note": the gesture belongs to this
#: note.  ``shift``/``legato`` carry no direction and the destination fret
#: decides it.
_OUTGOING_SLIDE_MARKERS = {
    "outdownwards",
    "outupwards",
    "shiftslideto",
    "legatoslideto",
    "shift",
    "legato",
    "shift_up",
    "shift_down",
    "up",
    "down",
}
#: Techniques a slide marker must never replace: one note has one technique,
#: and a legato pair is stronger evidence than a slide flag on the same note.
_PROTECTED_TECHNIQUES = frozenset({"hammer_on", "pull_off"})
#: Tolerance for "this note starts exactly where the previous one ends".
_BEAT_EPSILON = 1e-3
#: A slide names a destination only when the next note of the same string
#: starts at most this many beats after the slid note ends.  Guitar Pro draws
#: the line between the two note heads, so a note further away is a different
#: gesture; the slide stays open-ended instead.
_SLIDE_DESTINATION_WINDOW_BEATS = 1.0


def _resolve_techniques(notes: list[GuitarProNote]) -> None:
    """Turn raw Guitar Pro markers into chart techniques.

    Guitar Pro stores H/P and slides per note, but what the tablature shows is
    a relation between two neighbouring notes on the same string. This pass:

    * puts ``hammer_on`` / ``pull_off`` on the **target** note only, choosing
      the direction from the fret interval (docs/TAB_NOTATION.md);
    * accepts both encodings of the hammer flag (destination-only, as GP5
      writes it, and origin-only, which some GPIF exporters produce);
    * keeps a slide *out* (``out*``, ``shift*``, ``legato*``) on this note and
      gives it the next note of the same string as its destination, when that
      note starts where the slide ends;
    * moves a slide *in* (``into*``) to the previous note of the same string,
      which is the source of the drawn line; this note keeps its own plain
      attack.

    A slide never takes a note away from a hammer-on/pull-off pair, and it
    never appears on more than one side of the same note.

    Notes without a string (a non-guitar track) keep ``technique == "none"``.
    """
    by_string: dict[int, list[GuitarProNote]] = {}
    for note in notes:
        if note.string is None:
            continue
        by_string.setdefault(int(note.string), []).append(note)

    for string_notes in by_string.values():
        string_notes.sort(key=lambda item: (item.start_beat, item.fret or 0))
        # H/P is resolved for the whole string first: a slide marker on one of
        # the two notes must see the legato pair already in place, otherwise
        # the outcome would depend on the visit order.
        _resolve_hammer_pull(string_notes)
        _resolve_slides(string_notes)
        # A hidden tie head must not own the only copy of a gesture.
        _retarget_tied_techniques(string_notes)


def _resolve_hammer_pull(string_notes: list[GuitarProNote]) -> None:
    """Place ``hammer_on`` / ``pull_off`` on the target note of each pair."""
    for index, note in enumerate(string_notes):
        if note.muted:
            note.technique = "dead"
            continue

        previous = string_notes[index - 1] if index > 0 else None
        following = (
            string_notes[index + 1] if index + 1 < len(string_notes) else None
        )

        wants_hammer = note.raw_hammer_destination or note.raw_hammer_origin
        if not wants_hammer or note.technique != "none":
            continue

        target: GuitarProNote | None = note
        source: GuitarProNote | None = previous
        if note.raw_hammer_origin and not note.raw_hammer_destination:
            # Origin-only encoding: the letter belongs to the next note,
            # which must start right where this one ends.
            if (
                following is not None
                and following.start_beat - note.start_beat
                <= max(0.5, note.duration_beats * 1.5)
            ):
                target, source = following, note
            else:
                target, source = None, None
        if (
            target is not None
            and source is not None
            and target.fret is not None
            and source.fret is not None
            and target.fret != source.fret
        ):
            target.technique = (
                "hammer_on" if int(target.fret) > int(source.fret) else "pull_off"
            )


def _resolve_slides(string_notes: list[GuitarProNote]) -> None:
    """Place slide gestures on the note that owns them."""
    for index, note in enumerate(string_notes):
        if note.muted or not note.raw_slides:
            continue

        markers = set(note.raw_slides)
        previous = string_notes[index - 1] if index > 0 else None
        following = (
            string_notes[index + 1] if index + 1 < len(string_notes) else None
        )
        direction = _slide_direction(markers)

        # A slide into this note is drawn from the previous note head, so the
        # gesture is stored on the previous note and this one stays plain.
        # Retargeting it to the *following* note (the old fallback) drew a
        # diagonal to a note Guitar Pro never mentioned.
        if markers & _INCOMING_SLIDE_MARKERS and _slide_pair(previous, note):
            _apply_slide(previous, note, direction)

        # A slide out of this note goes to the very next note of the string.
        outgoing = markers & _OUTGOING_SLIDE_MARKERS
        if outgoing or not markers & _INCOMING_SLIDE_MARKERS:
            destination = following if _slide_pair(note, following) else None
            _apply_slide(note, destination, direction)


def _slide_direction(markers: set[str]) -> str | None:
    up = bool(markers & _SLIDE_UP_MARKERS)
    down = bool(markers & _SLIDE_DOWN_MARKERS)
    if up and not down:
        return "up"
    if down and not up:
        return "down"
    return None


def _slide_pair(
    origin: GuitarProNote | None, destination: GuitarProNote | None
) -> bool:
    """Whether ``destination`` is the Guitar Pro destination of ``origin``.

    Both notes are neighbours on the same string; the destination must start
    where the slide ends, within a small window.  A note that starts earlier
    (an overlap) or much later is not the destination the file describes.
    """
    if origin is None or destination is None:
        return False
    if origin.muted or origin.fret is None or destination.fret is None:
        return False
    if destination.start_beat <= origin.start_beat + _BEAT_EPSILON:
        return False
    gap = destination.start_beat - (origin.start_beat + origin.duration_beats)
    return gap <= _SLIDE_DESTINATION_WINDOW_BEATS


def _apply_slide(
    holder: GuitarProNote,
    destination: GuitarProNote | None,
    direction: str | None,
) -> None:
    """Store a slide gesture on ``holder``; ``destination`` may be ``None``.

    ``holder`` keeps its technique when it is already the target of a legato
    pair or a slide of its own: one note carries one primary technique.
    """
    if holder.muted:
        return
    if holder.technique in _PROTECTED_TECHNIQUES or holder.technique == "slide":
        return

    holder.technique = "slide"
    if (
        destination is not None
        and holder.fret is not None
        and destination.fret is not None
    ):
        holder.slide_target_fret = int(destination.fret)
        if destination.fret > holder.fret:
            holder.slide_direction = "up"
        elif destination.fret < holder.fret:
            holder.slide_direction = "down"
    if holder.slide_direction is None:
        holder.slide_direction = direction or "up"

    if (
        holder.slide_target_fret is not None
        and holder.fret is not None
        and int(holder.slide_target_fret) != int(holder.fret)
    ):
        holder.slide_semitones = float(
            int(holder.slide_target_fret) - int(holder.fret)
        )
        holder.slide_reach_beats = max(0.05, holder.duration_beats)
    else:
        holder.slide_semitones = -2.0 if holder.slide_direction == "down" else 2.0
        holder.slide_reach_beats = max(0.05, holder.duration_beats * 0.5)


def _retarget_tied_techniques(string_notes: list[GuitarProNote]) -> None:
    """Keep a gesture on the attack of a tie chain, never on a hidden head.

    The tablature and the game draw one continuous note for a tie chain and do
    not draw the heads, so a slide (or a legato target) written on a head would
    disappear.  The head is a continuation of the same sounding note, so the
    gesture is stored on the attack that starts the chain instead.
    """
    origin_by_pitch: dict[int, GuitarProNote] = {}
    for note in string_notes:
        if note.tied:
            origin = origin_by_pitch.get(note.midi_note)
            if origin is None or note.technique in {"none", "dead"}:
                continue
            if origin.technique != "none":
                continue
            origin.technique = note.technique
            origin.slide_direction = note.slide_direction
            origin.slide_target_fret = note.slide_target_fret
            origin.slide_semitones = note.slide_semitones
            origin.slide_reach_beats = note.slide_reach_beats
            note.technique = "none"
            note.slide_direction = None
            note.slide_target_fret = None
            note.slide_semitones = 0.0
            note.slide_reach_beats = 0.0
            continue
        origin_by_pitch[note.midi_note] = note


# ---------------------------------------------------------------------------
# GP7/GP8 (.gp / .gp7 ZIP + Content/score.gpif)
# ---------------------------------------------------------------------------

def _parse_gpif_zip(data: bytes) -> GuitarProDocument:
    if not data.startswith(b"PK"):
        raise GuitarProParseError(
            "The .gp/.gp7 file is not a ZIP archive; it is damaged or not a Guitar Pro 7+ document"
        )
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = _find_gpif_member(archive)
            if info is None:
                raise GuitarProParseError(
                    "Guitar Pro archive does not contain Content/score.gpif"
                )
            if info.file_size > MAX_GPIF_BYTES:
                raise GuitarProParseError("Guitar Pro score is too large to import")
            raw_xml = archive.read(info)
    except GuitarProParseError:
        raise
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        NotImplementedError,
        RuntimeError,
        OSError,
    ) as exc:
        raise GuitarProParseError(
            "Could not read the Guitar Pro ZIP archive; the file is damaged"
        ) from exc

    if b"<!DOCTYPE" in raw_xml.upper() or b"<!ENTITY" in raw_xml.upper():
        raise GuitarProParseError("Guitar Pro score contains a forbidden XML declaration")

    try:
        root = ElementTree.fromstring(raw_xml)
    except ElementTree.ParseError as exc:
        raise GuitarProParseError("Could not parse the Guitar Pro score XML") from exc

    # GPIF normally has no namespace, but some exporters add one. Local-name
    # matching keeps the reader independent of that detail.
    for element in root.iter():
        if isinstance(element.tag, str) and element.tag.startswith("{"):
            element.tag = element.tag.split("}", 1)[1]

    return _GpifReader(root).read()


def _find_gpif_member(archive: zipfile.ZipFile):
    for info in archive.infolist():
        if info.filename.lower() == "content/score.gpif":
            return info
    return None


class _GpifReader:
    """Minimal GPIF reader: tempo, meter, lead track notes, dead notes, bends."""

    _NOTE_VALUES = {
        "long": 16.0,
        "doublewhole": 8.0,
        "whole": 4.0,
        "half": 2.0,
        "quarter": 1.0,
        "eighth": 0.5,
        "16th": 0.25,
        "32nd": 0.125,
        "64th": 0.0625,
        "128th": 0.03125,
        "256th": 0.015625,
    }

    def __init__(self, root: ElementTree.Element):
        self.root = root
        self.rhythms: dict[str, float] = {}
        self.notes: dict[str, ElementTree.Element] = {}
        self.beats: dict[str, ElementTree.Element] = {}
        self.voices: dict[str, ElementTree.Element] = {}
        self.bars: dict[str, ElementTree.Element] = {}
        self.master_starts: list[float] = []
        self.master_lengths: list[float] = []
        self.bars_of_master: list[list[str]] = []
        #: ``(track_index, staff_index) -> [(master_bar_index, bar_id), ...]``
        self.bars_for_staff: dict[tuple[int, int], list[tuple[int, str]]] = {}

    def read(self) -> GuitarProDocument:
        document = GuitarProDocument()
        self._read_rhythms()
        self._read_ids("Notes", "Note", self.notes)
        self._read_ids("Beats", "Beat", self.beats)
        self._read_ids("Voices", "Voice", self.voices)
        self._read_ids("Bars", "Bar", self.bars)

        self._read_master_bars(document)
        self._read_tempo(document)

        tracks = self._find_all("Tracks/Track")
        self._map_bars_to_staves(tracks)

        best_notes: list[GuitarProNote] = []
        best_tuning: list[int] = []
        best_capo = 0
        for track_index, track in enumerate(tracks):
            if self._is_drum_track(track):
                continue
            track_notes, tuning, capo = self._read_track(track_index, track)
            if len(track_notes) > len(best_notes):
                best_notes = track_notes
                best_tuning = tuning
                best_capo = capo
        _resolve_techniques(best_notes)
        document.notes = best_notes
        document.tuning = best_tuning
        document.capo = best_capo
        document.notes.sort(key=lambda note: (note.start_beat, note.midi_note))
        return document

    # -- helpers ---------------------------------------------------------
    def _find_all(self, path: str):
        return self.root.findall(path)

    def _read_ids(self, container: str, item: str, target: dict) -> None:
        node = self.root.find(container)
        if node is None:
            return
        for child in node.findall(item):
            identifier = child.get("id")
            if identifier is not None:
                target[identifier] = child

    def _read_rhythms(self) -> None:
        node = self.root.find("Rhythms")
        if node is None:
            return
        for rhythm in node.findall("Rhythm"):
            identifier = rhythm.get("id")
            if identifier is None:
                continue
            value = 1.0
            note_value = rhythm.findtext("NoteValue")
            if note_value:
                value = self._NOTE_VALUES.get(note_value.strip().lower(), 1.0)
            dots_node = rhythm.find("AugmentationDot")
            if dots_node is not None:
                try:
                    dots = max(0, int(dots_node.get("count", "0") or 0))
                except ValueError:
                    dots = 0
                if dots > 0:
                    value *= 2.0 - 2.0 ** (-dots)
            tuplet = rhythm.find("PrimaryTuplet")
            if tuplet is not None:
                try:
                    numerator = int(tuplet.get("num", "0") or 0)
                    denominator = int(tuplet.get("den", "0") or 0)
                except ValueError:
                    numerator = denominator = 0
                if numerator > 0 and denominator > 0:
                    value *= denominator / numerator
            self.rhythms[identifier] = value

    def _read_master_bars(self, document: GuitarProDocument) -> None:
        node = self.root.find("MasterBars")
        if node is None:
            return
        beat = 0.0
        first = True
        for master_bar in node.findall("MasterBar"):
            numerator, denominator = 4, 4
            time_text = (master_bar.findtext("Time") or "").strip()
            if "/" in time_text:
                try:
                    numerator_text, denominator_text = time_text.split("/", 1)
                    numerator = int(numerator_text)
                    denominator = int(denominator_text)
                except ValueError:
                    numerator, denominator = 4, 4
            if numerator <= 0 or denominator <= 0:
                numerator, denominator = 4, 4
            length = numerator * 4.0 / denominator
            self.master_starts.append(beat)
            self.master_lengths.append(length)
            self.bars_of_master.append(
                _split_ids(master_bar.findtext("Bars") or "")
            )
            if first:
                document.time_signature = (numerator, denominator)
                document.time_signature_changes.append((beat, numerator, denominator))
                first = False
            elif (numerator, denominator) != document.time_signature_changes[-1][1:]:
                document.time_signature_changes.append((beat, numerator, denominator))
            beat += length

    def _read_tempo(self, document: GuitarProDocument) -> None:
        automations = self.root.find("MasterTrack/Automations")
        if automations is None:
            return
        for automation in automations.findall("Automation"):
            if (automation.findtext("Type") or "").strip() != "Tempo":
                continue
            value_text = (automation.findtext("Value") or "").strip()
            parts = value_text.split()
            try:
                bpm = float(parts[0]) if parts else 0.0
            except ValueError:
                continue
            if not _valid_bpm(bpm):
                continue
            try:
                bar_index = int((automation.findtext("Bar") or "0").strip())
                position = float((automation.findtext("Position") or "0").strip())
            except ValueError:
                bar_index, position = 0, 0.0
            if 0 <= bar_index < len(self.master_starts):
                beat = self.master_starts[bar_index] + max(
                    0.0, min(1.0, position)
                ) * self.master_lengths[bar_index]
            else:
                beat = 0.0
            document.tempo_changes.append((beat, bpm))
            if len(document.tempo_changes) == 1:
                document.bpm = bpm

        document.tempo_changes.sort(key=lambda item: item[0])
        if document.tempo_changes:
            document.bpm = document.tempo_changes[0][1]
            if document.tempo_changes[0][0] > 0.0:
                # The first written tempo applies from the start of the song.
                document.tempo_changes.insert(0, (0.0, document.bpm))

    def _is_drum_track(self, track: ElementTree.Element) -> bool:
        instrument_type = (track.findtext("InstrumentSet/Type") or "").lower()
        name = (track.findtext("Name") or "").lower()
        if "drum" in instrument_type or "percussion" in instrument_type:
            return True
        if "drum" in name or "percussion" in name:
            return True
        return False

    def _map_bars_to_staves(self, tracks: list[ElementTree.Element]) -> None:
        """Distribute the flat ``MasterBar/Bars`` list over tracks and staves.

        GPIF stores one flat bar-id list per master bar.  The list is read as
        track 0 staff 0, track 0 staff 1, ..., track 1 staff 0, ...; ``-1``
        marks an empty bar and skips to the next track.
        """
        staves_per_track = [
            max(1, len(track.findall("Staves/Staff"))) for track in tracks
        ]
        for master_index, bar_ids in enumerate(self.bars_of_master):
            track_index = 0
            staff_index = 0
            for bar_id in bar_ids:
                if bar_id == "-1":
                    track_index += 1
                    staff_index = 0
                    continue
                if track_index >= len(tracks):
                    break
                key = (track_index, staff_index)
                self.bars_for_staff.setdefault(key, []).append((master_index, bar_id))
                staff_index += 1
                if staff_index >= staves_per_track[track_index]:
                    staff_index = 0
                    track_index += 1

    def _read_track(
        self, track_index: int, track: ElementTree.Element
    ) -> tuple[list[GuitarProNote], list[int], int]:
        tuning: list[int] = []
        capo = 0
        staves = track.findall("Staves/Staff")
        #: Notes per voice slot (0 = first voice, 1 = second). Voices are
        #: independent layers, so a tie is resolved inside its own voice and can
        #: never swallow an attack of the other one, even when both play the
        #: same string and pitch.
        voice_notes: dict[int, list[GuitarProNote]] = {}
        #: ``(master_index, bar_id)`` already read for this track. Two staves
        #: can reference the same bar (a doubled/tab view of one part); reading
        #: it twice would emit every note twice.
        seen_bars: set[tuple[int, str]] = set()
        for staff_index, staff in enumerate(staves):
            staff_tuning = self._read_tuning(staff)
            if staff_tuning and not tuning:
                tuning = staff_tuning
            if not capo:
                capo = self._read_capo(staff)
            for master_index, bar_id in self.bars_for_staff.get(
                (track_index, staff_index), []
            ):
                if master_index >= len(self.master_starts):
                    continue
                if (master_index, bar_id) in seen_bars:
                    continue
                seen_bars.add((master_index, bar_id))
                bar = self.bars.get(bar_id)
                if bar is None:
                    continue
                voice_ids = [
                    item
                    for item in _split_ids(bar.findtext("Voices") or "")
                    if item not in ("", "-1")
                ]
                # A GP bar holds up to two voices. They are layers of the same
                # bar, not a sequence: both start at the bar line, so each one
                # gets its own cursor. Reading only the first voice silently
                # dropped every note that lives in the second one.
                for slot, voice_id in enumerate(voice_ids):
                    voice = self.voices.get(voice_id)
                    if voice is None:
                        continue
                    self._read_voice(
                        voice,
                        master_index,
                        staff_tuning,
                        voice_notes.setdefault(slot, []),
                    )
        result: list[GuitarProNote] = []
        for slot in sorted(voice_notes):
            result.extend(voice_notes[slot])
        return result, tuning, capo

    def _read_voice(
        self,
        voice: ElementTree.Element,
        master_index: int,
        staff_tuning: list[int],
        result: list[GuitarProNote],
    ) -> None:
        """Read one voice of a bar into ``result`` (one voice only)."""
        beat_ids = _split_ids(voice.findtext("Beats") or "")
        cursor = self.master_starts[master_index]
        #: Duration of the last real beat of this voice. A placeholder slot has
        #: no rhythm of its own, so it re-uses it: the cursor must always move,
        #: otherwise every later note of the voice shifts left and lands on top
        #: of the other voice's notes.
        last_duration = 0.0
        for beat_id in beat_ids:
            beat = self.beats.get(beat_id)
            if beat_id in ("", "-1") or beat is None:
                cursor += last_duration or _DEFAULT_BEAT_BEATS
                continue
            rhythm_node = beat.find("Rhythm")
            rhythm_id = rhythm_node.get("ref") if rhythm_node is not None else None
            duration = self.rhythms.get(rhythm_id or "", 1.0)
            if duration <= 0.0:
                duration = 1.0
            last_duration = duration

            # A grace beat is an ornament, not a time slot: the beat carries
            # ``<GraceNotes>BeforeBeat</GraceNotes>`` and its rhythm does not
            # count towards the bar (a bar with graces would otherwise sum to
            # more than its meter). The grace sounds just before the beat and
            # the following note keeps its position.
            grace_kind = (beat.findtext("GraceNotes") or "").strip()
            grace = bool(grace_kind) and grace_kind.lower() not in {"none", "no"}
            start_beat = max(0.0, cursor - duration) if grace else cursor

            note_container = beat.find("Notes")
            note_ids = _split_ids(
                (note_container.text or "") if note_container is not None else ""
            )
            for note_id in note_ids:
                note_node = self.notes.get(note_id)
                if note_node is None:
                    continue
                parsed = self._read_note(
                    note_node, start_beat, duration, staff_tuning, grace=grace
                )
                if parsed is None:
                    continue
                result.append(parsed)
            if not grace:
                cursor += duration

    def _read_capo(self, staff: ElementTree.Element) -> int:
        for prop in staff.findall("Properties/Property"):
            if prop.get("name") != "CapoFret":
                continue
            value = _property_int(prop, "Fret")
            if value is None:
                value = _property_int(prop, "Number")
            if value is None:
                continue
            return max(0, min(12, value))
        return 0

    def _read_tuning(self, staff: ElementTree.Element) -> list[int]:
        for prop in staff.findall("Properties/Property"):
            if prop.get("name") != "Tuning":
                continue
            pitches_text = (prop.findtext("Pitches") or "").strip()
            if not pitches_text:
                return []
            try:
                values = [int(part) for part in pitches_text.split()]
            except ValueError:
                return []
            # GPIF lists tuning from the lowest string to the highest; the
            # model stores string 1 (high E) first.
            return list(reversed(values))
        return []

    def _read_note(
        self,
        note: ElementTree.Element,
        start_beat: float,
        duration_beats: float,
        tuning: list[int],
        *,
        grace: bool = False,
    ) -> GuitarProNote | None:
        tie_node = note.find("Tie")
        tie_destination = bool(
            tie_node is not None
            and (tie_node.get("destination") or "").lower() == "true"
        )

        properties: dict[str, ElementTree.Element] = {}
        for prop in note.findall("Properties/Property"):
            name = prop.get("name")
            if name:
                properties[name] = prop

        muted = _property_enabled(properties.get("Muted"))
        midi_note = _property_int(properties.get("Midi"), "Number")
        string_value = _property_int(properties.get("String"), "String")
        fret = _property_int(properties.get("Fret"), "Fret")

        # GPIF numbers the strings from the lowest one (0) to the highest, the
        # chart from the highest (0) to the lowest: invert. The chord diagrams
        # in the same file confirm it (``string="0"`` is the muted low E in an
        # open C), and ``Pitches[string] + fret`` equals the note's ``Midi``.
        string_count = len(tuning) if len(tuning) >= 2 else _CHART_STRINGS
        chart_string: int | None = None
        if string_value is not None and 0 <= string_value < string_count:
            candidate = string_count - 1 - string_value
            if 0 <= candidate < _CHART_STRINGS:
                chart_string = candidate

        if midi_note is None and chart_string is not None and fret is not None:
            # A note without ``Midi`` still gets its pitch from the staff
            # tuning, which is stored highest string first like the chart.
            midi_note = tuning[chart_string] + fret
        if midi_note is None or not 0 <= midi_note <= 127:
            return None

        result = GuitarProNote(
            start_beat=max(0.0, start_beat),
            duration_beats=max(0.0, duration_beats),
            midi_note=midi_note,
            muted=muted,
            string=chart_string,
            fret=fret if fret is not None and 0 <= fret <= 36 else None,
            # A tie head keeps its written position and fret; the flag tells
            # the client to draw the arc and skip scoring.
            tied=tie_destination,
        )
        if muted:
            result.technique = "dead"
        # A grace note is declared on the beat, not on the note: the same
        # ``gr`` effect the editor and the game draw.
        if grace:
            result.effects.append("grace")

        # Combined effects (GPIF properties with <Enable/>).
        for property_name, effect_name in (
            ("Vibrato", "vibrato"),
            ("PalmMute", "palm_mute"),
            ("LetRing", "let_ring"),
            ("Staccato", "staccato"),
            ("Accentuated", "accent"),
            ("HeavyAccentuated", "heavy_accent"),
            ("Ghost", "ghost"),
            ("TremoloPicking", "tremolo"),
            ("Trill", "trill"),
            ("Grace", "grace"),
            ("Tapping", "tapping"),
            ("Tapped", "tapping"),
            ("LeftHandTapped", "tapping"),
        ):
            if _property_enabled(properties.get(property_name)):
                result.effects.append(effect_name)

        harmonic = properties.get("Harmonic")
        if harmonic is not None:
            kind = (harmonic.findtext("Type") or "").strip().lower()
            if "pinch" in kind:
                result.effects.append("harmonic_pinch")
            elif "artificial" in kind or "tap" in kind:
                result.effects.append("harmonic_artificial")
            else:
                result.effects.append("harmonic_natural")

        result.effects = sorted(set(result.effects))

        # H/P: GPIF (GP7/GP8) stores the two ends of the legato pair as
        # ``HopoOrigin`` / ``HopoDestination``; some GP6-era exporters use
        # ``HammerPull`` with explicit Origin/Destination children instead.
        # Whichever side is present, ``_resolve_techniques`` puts the letter on
        # the target note only.
        for name, is_destination in (
            ("HopoOrigin", False),
            ("HopoDestination", True),
            ("HammerPull", None),
        ):
            prop = properties.get(name)
            # A present property is enabled: GPIF writes either ``<Enable/>``
            # or the value itself, never ``<Enable>false</Enable>``.
            if prop is None:
                continue
            if is_destination is None:
                origin = _flag_true(prop.find("Origin"))
                destination = _flag_true(prop.find("Destination"))
                if not origin and not destination:
                    destination = True
                result.raw_hammer_origin = result.raw_hammer_origin or origin
                result.raw_hammer_destination = result.raw_hammer_destination or destination
            elif is_destination:
                result.raw_hammer_destination = True
            else:
                result.raw_hammer_origin = True

        slide = properties.get("Slide")
        # GPIF writes a slide as ``<Property name="Slide"><Flags>8</Flags>``
        # and normally has no ``<Enable/>`` child at all (a real GP7/GP8
        # ``score.gpif`` never has one).  So the node is active unless an
        # ``<Enable>false</Enable>`` says otherwise, and no flags (or flags 0)
        # means no slide: a leftover, disabled property must not turn every
        # note into a shift slide, which is what the old fallback did.
        if slide is not None and _property_not_disabled(slide):
            flags = _property_child_int(slide)
            markers: list[str] = []
            if flags:
                # GPIF slide flags (one bit per stored SlideType):
                # 1 shift, 2 legato, 4 out downwards, 8 out upwards,
                # 16 in from below, 32 in from above, 64/128 pick scrape.
                # Shift/legato carry no direction: the destination fret or the
                # neighbouring note decides it in ``_resolve_techniques``.
                if flags & 1:
                    markers.append("shift")
                if flags & 2:
                    markers.append("legato")
                if flags & 4:
                    markers.append("outdownwards")
                if flags & 8:
                    markers.append("outupwards")
                if flags & 16:
                    markers.append("intofrombelow")
                if flags & 32:
                    markers.append("intofromabove")
            result.raw_slides = markers

        if not muted and _property_enabled(properties.get("Bended")):
            (
                result.bend_semitones,
                result.bend_reach_beats,
                result.bend_release_semitones,
                result.bend_release_beats,
            ) = _gpif_bend_curve(
                origin=_property_float(properties.get("BendOriginValue")),
                destination=_property_float(properties.get("BendDestinationValue")),
                offset=_property_float(properties.get("BendDestinationOffset")),
                middle1=_property_float(properties.get("BendMiddleValue1")),
                middle2=_property_float(properties.get("BendMiddleValue2")),
                duration_beats=duration_beats,
            )
        return result


def _gpif_bend_curve(
    *,
    origin: float | None,
    destination: float | None,
    offset: float | None,
    middle1: float | None,
    middle2: float | None,
    duration_beats: float,
) -> tuple[float, float, float, float]:
    """Bend (peak, reach, release amount, release position) from GPIF properties.

    GPIF stores one bend segment per note as ``origin``/``destination`` in 50
    units per semitone plus the destination offset in percent of the note, and
    may add two middle values. A bend up is ``origin = 0`` with the peak in the
    destination; a release is usually written as ``origin = peak``,
    ``destination = 0`` (the note starts at the peak and comes back down over
    the offset). Anything else is approximated from the highest value as the
    peak and the final destination as the release — good enough for the
    tablature, where the curve only has to show how far and how long.
    """
    values = {
        "origin": 0.0 if origin is None else max(0.0, origin),
        "destination": 0.0 if destination is None else max(0.0, destination),
        "middle1": 0.0 if middle1 is None else max(0.0, middle1),
        "middle2": 0.0 if middle2 is None else max(0.0, middle2),
    }
    peak = max(values.values())
    if peak < 25.0:
        return 0.0, 0.0, 0.0, 0.0
    semitones = peak / 50.0
    position = max(0.0, min(1.0, (offset or 0.0) / 100.0))
    peak_at_attack = values["origin"] >= peak - 1.0
    reach = 0.0 if peak_at_attack else duration_beats * position
    # The release is the value the note comes back to: the destination when it
    # is below the peak (a release), otherwise the lower middle point — but only
    # when a middle value actually exists.
    release_target = values["destination"]
    if release_target >= peak - 1.0:
        middles = [value for value in (values["middle1"], values["middle2"]) if value > 0.0]
        release_target = min(middles) if middles else peak
    release_semitones = 0.0
    release_beats = 0.0
    if release_target < peak - 1.0 and position > 0.0:
        release_semitones = (peak - release_target) / 50.0
        release_beats = max(duration_beats * position, reach)
    if release_semitones <= 0.0:
        return semitones, max(0.0, reach), 0.0, 0.0
    return (
        semitones,
        max(0.0, reach),
        release_semitones,
        min(release_beats, duration_beats),
    )


def _split_ids(value: str) -> list[str]:
    return [part for part in value.replace("\n", " ").split() if part]


def _property_enabled(prop: ElementTree.Element | None) -> bool:
    if prop is None:
        return False
    return prop.find("Enable") is not None


def _property_not_disabled(prop: ElementTree.Element | None) -> bool:
    """Whether a value-style GPIF property is switched on.

    Boolean properties carry ``<Enable/>``, but multi-value properties such as
    ``Slide`` are written as their value only
    (``<Property name="Slide"><Flags>8</Flags></Property>``, no ``Enable``
    node at all).  A missing ``<Enable>`` therefore means *present*, and only
    an explicit ``<Enable>false</Enable>`` switches the property off.
    """
    if prop is None:
        return False
    enable = prop.find("Enable")
    return enable is None or _flag_true(enable)


def _flag_true(element: ElementTree.Element | None) -> bool:
    """Read a GPIF boolean child such as ``<Origin>true</Origin>``.

    A present-but-empty element (``<Origin/>``) also means *true*: that is how
    GPIF writes an enabled flag without a value.
    """
    if element is None:
        return False
    text = (element.text or "").strip().lower()
    if not text:
        return True
    return text not in {"false", "0", "no"}


def _property_int(prop: ElementTree.Element | None, child: str) -> int | None:
    if prop is None:
        return None
    try:
        return int((prop.findtext(child) or "").strip())
    except (TypeError, ValueError):
        return None


def _property_float(prop: ElementTree.Element | None) -> float | None:
    if prop is None:
        return None
    text = (prop.findtext("Float") or prop.findtext("Number") or "").strip()
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _property_child_int(prop: ElementTree.Element | None) -> int | None:
    """Read the first child value of a GPIF property.

    GPIF names the child inconsistently (``<Number>``, ``<String>``,
    ``<Fret>``, or a bare value for flags), so the name is not relied on.
    """
    if prop is None:
        return None
    for child in prop:
        text = (child.text or "").strip()
        if not text:
            continue
        try:
            return int(float(text))
        except ValueError:
            continue
    text = (prop.text or "").strip()
    if text:
        try:
            return int(float(text))
        except ValueError:
            return None
    return None


# ---------------------------------------------------------------------------
# MIDI generation
# ---------------------------------------------------------------------------
def _build_midi(document: GuitarProDocument) -> bytes:
    import mido

    midi = mido.MidiFile(type=1, ticks_per_beat=_TICKS_PER_BEAT)
    conductor_events: list[tuple[int, int, mido.Message]] = []
    lead_events: list[tuple[int, int, mido.Message]] = []

    def add_conductor(tick: float, order: int, message) -> None:
        conductor_events.append((_tick(tick), order, message))

    def add_lead(tick: float, order: int, message) -> None:
        lead_events.append((_tick(tick), order, message))

    add_conductor(0.0, 0, mido.MetaMessage("track_name", name="Conductor"))
    add_conductor(0.0, 1, mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(document.bpm)))
    for beat, bpm in document.tempo_changes:
        if _valid_bpm(bpm):
            add_conductor(beat, 1, mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(bpm)))

    for beat, numerator, denominator in document.time_signature_changes:
        add_conductor(
            beat,
            2,
            mido.MetaMessage(
                "time_signature",
                numerator=numerator,
                denominator=denominator,
                clocks_per_click=24,
                notated_32nd_notes_per_beat=8,
            ),
        )

    # RPN 0,0 with value 2 tells the client that a full pitch-wheel swing is
    # two semitones, matching the General MIDI default it already assumes.
    add_lead(0.0, 0, mido.Message("control_change", channel=0, control=101, value=0))
    add_lead(0.0, 0, mido.Message("control_change", channel=0, control=100, value=0))
    add_lead(0.0, 0, mido.Message("control_change", channel=0, control=6, value=2))

    # A tie head is written in the tablature but is not a new attack: it
    # continues the sound of the note it belongs to. The chart keeps both
    # heads; the MIDI gets one note-on at the attack and a note-off at the end
    # of the last tie head of the chain.
    tie_end_beats: dict[int, float] = {}
    origin_index: dict[tuple[int | None, int], int] = {}
    for index, note in enumerate(document.notes):
        if note.tied:
            origin = origin_index.get((note.string, note.midi_note))
            if origin is not None:
                tie_end_beats[origin] = max(
                    tie_end_beats.get(origin, 0.0),
                    note.start_beat + note.duration_beats,
                )
            continue
        origin_index[(note.string, note.midi_note)] = index

    for index, note in enumerate(document.notes):
        if note.tied:
            continue
        start_tick = _tick(note.start_beat)
        note_effects = set(note.effects or [])

        # MIDI approximations of the chart effects: palm mute/ghost darken the
        # attack, staccato halves the ring, harmonics sound an octave up.
        # Vibrato/trill/tremolo/tapping/grace/let ring stay chart-only here.
        velocity = 1 if note.muted else max(2, min(127, note.velocity or 90))
        if not note.muted:
            if "palm_mute" in note_effects:
                velocity = max(2, int(round(velocity * 0.7)))
            if "ghost" in note_effects:
                velocity = max(2, int(round(velocity * 0.6)))
            if "accent" in note_effects:
                velocity = min(127, int(round(velocity * 1.1)))
            if "heavy_accent" in note_effects:
                velocity = min(127, int(round(velocity * 1.2)))

        midi_pitch = note.midi_note
        if not note.muted and note_effects & {
            "harmonic_natural",
            "harmonic_artificial",
            "harmonic_pinch",
        }:
            midi_pitch = min(127, midi_pitch + 12)

        ring_beats = note.duration_beats
        if not note.muted and "staccato" in note_effects:
            ring_beats = max(0.05, ring_beats * 0.5)
        if index in tie_end_beats:
            # The tied head continues the sound instead of re-attacking it.
            ring_beats = max(ring_beats, tie_end_beats[index] - note.start_beat)

        duration_ticks = max(1, _tick(ring_beats))
        end_tick = start_tick + duration_ticks

        add_lead(
            note.start_beat,
            20,
            mido.Message("note_on", channel=0, note=midi_pitch, velocity=velocity),
        )
        add_lead(
            note.start_beat + ring_beats,
            30,
            mido.Message("note_off", channel=0, note=midi_pitch, velocity=0),
        )

        if note.muted or (
            note.bend_semitones < 0.5 and abs(note.slide_semitones) < 0.01
        ):
            # Reset a bend/slide left by an earlier note before this attack.
            add_lead(note.start_beat, 9, _pitch_wheel(0.0))
            continue

        if abs(note.slide_semitones) >= 0.01:
            # A slide is a pitch ramp from the written note to the destination,
            # never a pre-bend: the attack sounds at the written pitch. The
            # client scores it by accepting the source pitch at the start and
            # the target pitch by the end of the slide window.
            add_lead(note.start_beat, 9, _pitch_wheel(0.0))
            add_lead(
                note.start_beat + max(0.05, note.slide_reach_beats),
                15,
                _pitch_wheel(note.slide_semitones),
            )
            continue

        target = note.bend_semitones
        if note.bend_reach_beats <= 0.01:
            # Pre-bend: the wheel is already at the target when the note starts.
            add_lead(note.start_beat, 9, _pitch_wheel(target))
        else:
            add_lead(note.start_beat, 9, _pitch_wheel(0.0))
            add_lead(
                note.start_beat + note.bend_reach_beats,
                15,
                _pitch_wheel(target),
            )
        if note.bend_release_semitones > 0.01:
            # The bend comes back down: the wheel returns towards the written
            # pitch by the time the release completes.
            add_lead(
                note.start_beat
                + max(note.bend_release_beats, note.bend_reach_beats + 0.01),
                16,
                _pitch_wheel(target - note.bend_release_semitones),
            )

    # End both tracks after the last event, not only after the last note: a
    # tempo or meter change can sit beyond the final note, and the chart may
    # declare an outro (``total_beats``) with no notes in it. ``add_*`` take
    # beats, so the end is expressed in beats as well.
    last_beat = max(
        [document.total_beats]
        + [note.start_beat + note.duration_beats for note in document.notes]
        + [beat for beat, _bpm in document.tempo_changes]
        + [beat for beat, _n, _d in document.time_signature_changes]
    )
    add_conductor(last_beat, 99, mido.MetaMessage("end_of_track"))
    add_lead(last_beat, 99, mido.MetaMessage("end_of_track"))

    conductor = mido.MidiTrack()
    lead = mido.MidiTrack()
    midi.tracks.append(conductor)
    midi.tracks.append(lead)
    _fill_track(conductor, conductor_events)
    _fill_track(lead, lead_events)

    buffer = io.BytesIO()
    midi.save(file=buffer)
    return buffer.getvalue()


def _tick(beats: float) -> int:
    return max(0, int(round(float(beats) * _TICKS_PER_BEAT)))


def _pitch_wheel(semitones: float):
    import mido

    # The RPN above sets a two-semitone range, so one semitone is half of the
    # 8192-unit positive range.
    value = int(round(8192.0 * (semitones / 2.0)))
    return mido.Message("pitchwheel", channel=0, pitch=max(-8192, min(8191, value)))


def _fill_track(track, events: list[tuple[int, int, object]]) -> None:
    previous_tick = 0
    for tick, _order, message in sorted(events, key=lambda item: (item[0], item[1])):
        track.append(message.copy(time=max(0, tick - previous_tick)))
        previous_tick = tick


def _valid_bpm(value) -> bool:
    try:
        bpm = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(bpm) and 20.0 <= bpm <= 400.0
