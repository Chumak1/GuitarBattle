"""Pydantic schema of the ``ffchart`` song chart.

The chart is the source of truth for tabs, techniques and scoring; MIDI stays
the audio backing. See ``docs/SONG_CHART.md`` for the format and
``docs/TAB_NOTATION.md`` for the glyphs both renderers must draw.

Conventions enforced here (not only documented):

* ``string`` is 0 = high E .. 5 = low E, matching ``tuning[0]`` (high E) and
  Guitar Pro's own string numbering (GP string 1 = high E). The desktop client
  stores ``TabNote::stringIndex`` as 0 = low E, so it converts with
  ``5 - string`` when it builds the tablature.
* ``fret`` is the written fret even for a dead note; ``dead`` only changes the
  glyph (X) and removes the note from scoring.
* H/P is written on the **target** note only, exactly like Guitar Pro.
* ``accuracy_percent``-style values do not exist here: a chart is timing in
  beats, not seconds, so a tempo edit never retimes the tablature.

Everything the editor does not use yet (palm mute, vibrato, harmonics) has no
field on purpose: a second visual language would break parity with the game.
"""
from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.songs import TIME_SIGNATURE_DENOMINATORS

#: The first version of the editor is a six-string guitar tablature.
STRING_COUNT = 6
#: Highest fret the editor offers. The desktop client clamps its own neck
#: length separately; the chart is always written for a full 36-fret neck.
MAX_FRET = 36
#: Upper bound of notes in one chart. Far above any real song, low enough to
#: keep a malicious PUT from allocating a huge JSON document.
MAX_NOTES = 20000
#: ``docs/SONG_CHART.md`` techniques. ``dead`` is mirrored by ``dead = true``.
CHART_TECHNIQUES = ("none", "hammer_on", "pull_off", "slide", "dead")
#: Additive per-note effects (Guitar Pro notation). A note may combine several;
#: the primary ``technique`` stays independent (H/P, slide, dead).
CHART_EFFECTS = (
    "vibrato",
    "palm_mute",
    "let_ring",
    "staccato",
    "accent",
    "heavy_accent",
    "ghost",
    "harmonic_natural",
    "harmonic_artificial",
    "harmonic_pinch",
    "tapping",
    "trill",
    "tremolo",
    "grace",
)
#: Default tuning of an empty chart, high E first (the chart string order).
DEFAULT_TUNING: tuple[int, ...] = (64, 59, 55, 50, 45, 40)

#: Roles of the recorded audio in the timeline. Their volumes are a per-song
#: initial mix; the MIDI backing (synth) is deliberately not in this map.
AUDIO_VOLUME_ROLES = ("drums", "bass", "guitar", "others", "instrumental")
#: Defaults used when a chart does not set a volume for a role.
DEFAULT_AUDIO_VOLUMES = {
    "drums": 0.45,
    "bass": 0.45,
    "guitar": 0.45,
    "others": 0.45,
    "instrumental": 1.0,
}
#: Maximum (absolute) delay/lead of a recorded track relative to the chart
#: start, in beats. Negative = the audio starts before beat 0 (its lead-in is
#: trimmed; beat 0 enters the buffer at |offset|).
MAX_AUDIO_OFFSET_BEATS = 64.0


class ChartTempoChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    beat: float = Field(ge=0.0, le=200000.0)
    bpm: float = Field(ge=20.0, le=400.0)


class ChartTimeSignatureChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    beat: float = Field(ge=0.0, le=200000.0)
    numerator: int = Field(ge=1, le=32)
    denominator: int = Field(ge=1, le=32)

    @field_validator("denominator")
    @classmethod
    def validate_denominator(cls, value: int) -> int:
        if value not in TIME_SIGNATURE_DENOMINATORS:
            raise ValueError(
                "Time signature denominator must be one of 1, 2, 4, 8, 16, 32"
            )
        return value


class ChartNote(BaseModel):
    """One tablature note.

    ``id`` is assigned by the server when missing, so the editor can address a
    note across saves and a technique edit never renumbers the whole chart.
    """

    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(default=None, max_length=32)
    string: int = Field(ge=0, le=STRING_COUNT - 1)
    fret: int = Field(ge=0, le=MAX_FRET)
    start_beat: float = Field(ge=0.0, le=200000.0)
    duration_beats: float = Field(gt=0.0, le=64.0)
    velocity: int = Field(default=90, ge=1, le=127)
    technique: Literal["none", "hammer_on", "pull_off", "slide", "dead"] = "none"
    #: Additive combined effects (vibrato, palm mute, ...). Ordered as stored;
    #: the renderers draw every entry, the primary technique stays separate.
    effects: list[str] = Field(default_factory=list)
    slide_direction: Literal["up", "down"] | None = None
    slide_target_fret: int | None = Field(default=None, ge=0, le=MAX_FRET)
    bend_semitones: float = Field(default=0.0, ge=0.0, le=12.0)
    bend_reach_beats: float = Field(default=0.0, ge=0.0, le=8.0)
    #: Release of the bend back towards the written pitch: how many semitones
    #: come back down (0 = the bend is held to the end) and when the release
    #: completes, in beats from the note start. Additive: an older client keeps
    #: drawing only the bend up.
    bend_release_semitones: float = Field(default=0.0, ge=0.0, le=12.0)
    bend_release_beats: float = Field(default=0.0, ge=0.0, le=8.0)
    dead: bool = False
    #: Tie continuation (Guitar Pro ``NoteType.tie`` / ``<Tie destination>``).
    #: The note keeps its written start, duration, string, fret and velocity —
    #: Guitar Pro prints the same fret again with a tie arc — but it is not a
    #: new attack: the client draws the arc from the previous note of the same
    #: string and pitch and leaves the note out of scoring. Additive: an older
    #: client that does not know the field plays it as a normal attack.
    tied: bool = False

    @field_validator("effects")
    @classmethod
    def validate_effects(cls, value: list[str]) -> list[str]:
        result: list[str] = []
        for item in value:
            name = str(item).strip().lower()
            if name not in CHART_EFFECTS:
                raise ValueError(
                    f"Unknown effect {name!r}; expected one of {', '.join(CHART_EFFECTS)}"
                )
            if name not in result:
                result.append(name)
        return result

    @model_validator(mode="after")
    def normalise_technique(self) -> "ChartNote":
        # ``dead`` and ``technique == "dead"`` are two spellings of the same
        # state; keep both in sync so a client that reads either is right.
        if self.dead or self.technique == "dead":
            self.dead = True
            self.technique = "dead"
            self.slide_direction = None
            self.slide_target_fret = None
            return self

        if self.technique == "slide":
            self.slide_target_fret = (
                None if self.slide_target_fret is None else self.slide_target_fret
            )
            if self.slide_direction is None:
                if self.slide_target_fret is not None:
                    self.slide_direction = (
                        "up" if self.slide_target_fret > self.fret else "down"
                    )
                else:
                    self.slide_direction = "up"
        else:
            # Only a slide draws a slide glyph; stale fields from a previous
            # technique must not make the editor render two symbols at once.
            self.slide_direction = None
            self.slide_target_fret = None

        if self.technique != "none" and self.bend_semitones < 0.5:
            self.bend_semitones = 0.0
            self.bend_reach_beats = 0.0

        if self.bend_semitones < 0.5:
            self.bend_semitones = 0.0
            self.bend_reach_beats = 0.0

        # A release only exists together with a bend, and it can never come
        # back further than the bend went up.
        self.bend_release_semitones = min(
            max(0.0, self.bend_release_semitones), self.bend_semitones
        )
        if self.bend_release_semitones < 0.01 or self.bend_release_beats <= 0.0:
            self.bend_release_semitones = 0.0
            self.bend_release_beats = 0.0
        else:
            self.bend_release_beats = min(self.bend_release_beats, 8.0)

        return self


class ChartDocument(BaseModel):
    """The whole ``ffchart`` document (public and admin share this shape)."""

    model_config = ConfigDict(extra="forbid")

    format: Literal["ffchart"] = "ffchart"
    revision: int = Field(default=0, ge=0)
    source: str = Field(default="manual", max_length=32)
    tuning: list[int] = Field(default_factory=lambda: list(DEFAULT_TUNING))
    capo: int = Field(default=0, ge=0, le=12)
    tempo: float = Field(default=120.0, ge=20.0, le=400.0)
    time_signature: list[int] = Field(default_factory=lambda: [4, 4])
    #: Length of the song in beats, including an outro that has no notes (the
    #: instrumental/preview can run past the last chart note). Additive: an
    #: older client ignores it, an older chart normalises to the last note end.
    total_beats: float | None = Field(default=None, ge=0.0, le=200000.0)
    #: Per-role initial audio mix (0..1). Missing entries use the defaults;
    #: it never changes the MIDI backing or scoring.
    audio_volumes: dict[str, float] = Field(default_factory=dict)
    #: Per-role start offset in beats (0..64, positive = the audio starts later
    #: than the chart). Missing = 0; it never changes the MIDI backing/scoring.
    audio_offsets: dict[str, float] = Field(default_factory=dict)
    tempo_changes: list[ChartTempoChange] = Field(default_factory=list)
    time_signature_changes: list[ChartTimeSignatureChange] = Field(
        default_factory=list
    )
    notes: list[ChartNote] = Field(default_factory=list)

    @field_validator("tuning")
    @classmethod
    def validate_tuning(cls, value: list[int]) -> list[int]:
        if len(value) != STRING_COUNT:
            raise ValueError(
                f"Tuning must have exactly {STRING_COUNT} open-string notes"
            )
        for pitch in value:
            if not 0 <= pitch <= 127:
                raise ValueError("Tuning notes must be MIDI notes 0..127")
        for index in range(len(value) - 1):
            if value[index] < value[index + 1]:
                raise ValueError(
                    "Tuning must be listed from the highest string to the lowest"
                )
        return value

    @field_validator("time_signature")
    @classmethod
    def validate_time_signature(cls, value: list[int]) -> list[int]:
        if len(value) != 2:
            raise ValueError("time_signature must be [numerator, denominator]")
        numerator, denominator = value
        if not 1 <= numerator <= 32:
            raise ValueError("Time signature numerator must be 1..32")
        if denominator not in TIME_SIGNATURE_DENOMINATORS:
            raise ValueError(
                "Time signature denominator must be one of 1, 2, 4, 8, 16, 32"
            )
        return value

    @field_validator("notes")
    @classmethod
    def limit_notes(cls, value: list[ChartNote]) -> list[ChartNote]:
        if len(value) > MAX_NOTES:
            raise ValueError(f"A chart cannot hold more than {MAX_NOTES} notes")
        return value

    @field_validator("audio_volumes")
    @classmethod
    def validate_audio_volumes(cls, value: dict[str, float]) -> dict[str, float]:
        cleaned: dict[str, float] = {}
        for role, volume in value.items():
            name = str(role).strip().lower()
            if name not in AUDIO_VOLUME_ROLES:
                raise ValueError(
                    "Unknown audio role "
                    f"{name!r}; expected one of {', '.join(AUDIO_VOLUME_ROLES)}"
                )
            try:
                number = float(volume)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Volume for {name!r} must be a number") from exc
            cleaned[name] = max(0.0, min(1.0, number))
        return cleaned

    @field_validator("audio_offsets")
    @classmethod
    def validate_audio_offsets(cls, value: dict[str, float]) -> dict[str, float]:
        cleaned: dict[str, float] = {}
        for role, offset in value.items():
            name = str(role).strip().lower()
            if name not in AUDIO_VOLUME_ROLES:
                raise ValueError(
                    "Unknown audio role "
                    f"{name!r}; expected one of {', '.join(AUDIO_VOLUME_ROLES)}"
                )
            try:
                number = float(offset)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Offset for {name!r} must be a number") from exc
            cleaned[name] = max(
                -MAX_AUDIO_OFFSET_BEATS, min(MAX_AUDIO_OFFSET_BEATS, number)
            )
        return cleaned

    @model_validator(mode="after")
    def normalise_document(self) -> "ChartDocument":
        # A chart without an explicit map still needs the anchors the client
        # and the MIDI renderer read: tempo at beat 0 and meter at beat 0.
        changes = sorted(self.tempo_changes, key=lambda item: item.beat)
        if not changes or changes[0].beat > 0.0:
            changes.insert(0, ChartTempoChange(beat=0.0, bpm=self.tempo))
        else:
            self.tempo = changes[0].bpm
        self.tempo_changes = changes

        signatures = sorted(
            self.time_signature_changes, key=lambda item: item.beat
        )
        if not signatures or signatures[0].beat > 0.0:
            signatures.insert(
                0,
                ChartTimeSignatureChange(
                    beat=0.0,
                    numerator=self.time_signature[0],
                    denominator=self.time_signature[1],
                ),
            )
        else:
            self.time_signature = [
                signatures[0].numerator,
                signatures[0].denominator,
            ]
        self.time_signature_changes = signatures

        self.notes.sort(key=lambda note: (note.start_beat, note.string, note.fret))
        for index, note in enumerate(self.notes):
            if not note.id:
                note.id = f"n{index + 1}"

        # The song lasts at least until the last note ends; the editor sends
        # the audio-based length so the outro bars survive a save.
        last_note_end = max(
            (note.start_beat + note.duration_beats for note in self.notes),
            default=0.0,
        )
        if self.total_beats is None or self.total_beats < last_note_end:
            self.total_beats = last_note_end
        return self


class AdminSongChartResponse(BaseModel):
    """Admin payload: the chart plus the metadata the editor needs."""

    song_id: UUID
    #: Bumped on every save. The client caches by ``song_version`` + revision.
    revision: int
    source: str
    song_version: int
    updated_at: str | None = None
    chart: ChartDocument
