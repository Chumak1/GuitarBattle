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
