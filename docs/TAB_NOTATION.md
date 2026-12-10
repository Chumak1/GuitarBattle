# Tab technique notation (Guitar Pro style)

One specification for both renderers:

- the admin song editor (browser, SVG/Canvas),
- the in-game tablature (`GuitarBattle/Source/Midi/TablatureComponent.cpp`).

The chart data is shared, so a technique must look the same in the editor and in
the game. Do not invent a second visual language for the editor.

## Chart fields

Each chart note carries:

| Field | Values | Meaning |
|---|---|---|
| `technique` | `none`, `hammer_on`, `pull_off`, `slide`, `dead` | primary technique |
| `slide_direction` | `up`, `down` | only for `slide` |
| `slide_target_fret` | int or null | optional destination fret |
| `bend_semitones` | float | existing bend support |
| `bend_reach_beats` | float | existing bend timing |

`dead` is also mirrored as `isMuted` in the client model.

## Glyphs

| Technique | Guitar Pro notation | Placement |
|---|---|---|
| Hammer-on | **H** above the target note | above the string line, centred on the target note head |
| Pull-off | **P** above the target note | same as H |
| Slide up | diagonal line **/** from the source note to the target note | between the two note heads on the same string, rising to the right |
| Slide down | diagonal line **\\** from the source note to the target note | between the two note heads, falling to the right |
| Slide without target | short diagonal line **/** or **\\** attached to the note | immediately before/after the note head |
| Dead note | **X** instead of the fret number | inside the normal note position |
| Bend (existing) | curved arrow with the interval | above the note |

Rules:

- H/P is written only on the **target** note, never on both notes.
- A slide line connects the two notes only when the next chart note is on the
  same string and is the slide destination. Otherwise draw the short variant.
- Dead note replaces the digit; never draw both `X` and a fret number.
- Technique text uses the same uppercase style and colour as the note text:
  accent for the current/upcoming note, muted for past notes. Do not use a
  different font family in the editor.

## Sizes and spacing

- Technique letter height: about `0.65 ×` the fret digit height.
- Letter baseline: `1.15 ×` note radius above the string line.
- Slide line thickness: `max(1.0, noteRadius * 0.12)`; arrowhead optional and
  only if it does not collide with the next note.
- Keep a small horizontal gap between the letter/line and the note circle.

The exact pixel values may differ between the browser and JUCE because the
renderers scale differently, but the **relative** placement and glyphs must
match.

## Scoring semantics

- `hammer_on` / `pull_off`: the target pitch must sound at the target time; the
  attack may be softer than a picked note.
- `slide`: accept the source pitch at the start and the target pitch by the end
  of the slide window (same tolerance approach as bends).
- `dead`: **display and audio only, never scored**. A dead note is shown as X
  and still sounds in the backing, but it is not a scoring target:
  - not counted in `notes_total`, accuracy, perfect/good/miss counters, combo,
    XP, personal bests or rating;
  - missing it does not break the combo and does not count as a miss;
  - the game target cursor skips it automatically;
  - practice mode advances past it without waiting for an attack;
  - duels and online sessions exclude it for both players.

The chart still contains the dead note so the tablature, audio rendering and
editor show it. Only the scoring/target layer ignores it.

## Not in the first version

Palm mute (`P.M.` + dashed line), vibrato (`~`), harmonics, tapping, trills,
tremolo picking, ghost notes. The data model should leave room for them, but
the first editor/rendering pass implements only H/P, slide and dead note.

## Combined effects (first pass)

A chart note now carries `effects: string[]` in addition to `technique`. The
glyph set is shared by the game tablature and the admin editor:

| `effects` entry | Glyph | Meaning |
|---|---|---|
| `vibrato` | `~` | vibrato on one note (never several attacks) |
| `palm_mute` | `P.M.` | palm mute, plus a dashed spanner over the muted passage |
| `let_ring` | `let ring` | let ring, plus a bracket to the next note on the string |
| `staccato` | `.` (dot) | staccato |
| `accent` | `>` | accent |
| `heavy_accent` | `>>` | heavy accent |
| `ghost` | `(5)` parentheses | ghost note, drawn around the fret digit |
| `harmonic_natural` | diamond note head | natural harmonic |
| `harmonic_artificial` | `H<>` | artificial harmonic |
| `harmonic_pinch` | `P.H.` | pinch harmonic |
| `tapping` | `T` | tapping |
| `trill` | `tr~~` | trill |
| `tremolo` | `///` | tremolo picking |
| `grace` | `gr` + small grace note | grace note |

### Editor placement (Guitar Pro style)

The admin editor draws every effect individually from `note.effects`; it never
joins them into one badge string:

- three text rows above the head, vibrato closest, then trill/tremolo/
  artificial/pinch, then `P.M.` / `let ring` / `gr`; several effects in one row
  are laid out side by side and the group is centred on the note;
- `staccato` is a dot under the head, `ghost` parentheses around the digit,
  `harmonic_natural` a diamond around the digit, `grace` a small note before
  the head;
- `P.M.` is a dashed line and `let ring` a bracket under the staff, ending at
  the next note that ends the passage, so spanners never cover the next note;
- H/P, slide, bend and dead note keep the placement described above.

The in-game tablature still renders the compact badge list; moving it to the
same per-effect layout is a client-render follow-up.

Ties are merged into the base note's duration (one attack, longer capsule), so
a tied/vibrato note is never emitted as several notes.

## Note shape: duration capsule

The note head is a rounded rectangle (capsule) whose width is
`max(note diameter, duration_beats ? pixelsPerBeat)`. The fret digit sits at the
onset (left end), so the visual length is the written duration. Short notes stay
circular. A resolved hit flashes the capsule white/gold for ~320 ms (game).

MIDI rendering approximates effects where cheap: palm mute/ghost lower the
velocity, staccato halves the ring, harmonics sound an octave up. Vibrato,
trill, tremolo, tapping, grace and let ring are chart-only for now.
## Bend/slide timing (client)

The bend/slide target window follows the chart, not a fixed 0.9 s:
`deadline = reach_beats × 60 / bpm + 0.25 s`, clamped to 0.25–4 s; a pre-bend is
judged at the attack and an open-ended slide keeps a 0.35 s window. The reach
point is drawn as a small gold tick on the duration capsule (ramp, then hold).

Sustain (how long the final pitch is held) is **not** implemented yet: the
scoring formula still uses pitch × timing. Planned: pitch 50 % / attack 30 % /
sustain 20 %, with the bent destination used for the hold segment.
