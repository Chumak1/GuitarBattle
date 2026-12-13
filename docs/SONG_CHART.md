# Song chart: the source of truth for tabs and techniques

## Why

MIDI has no way to describe hammer-on, pull-off, slide or a dead note as chart
semantics. Converting Guitar Pro to MIDI and parsing the MIDI back therefore
loses exactly the information the player needs to see. The chart is the new
source of truth for **tabs and scoring**; MIDI remains the audio/backing file.

## Flow

### Guitar Pro upload
1. The admin uploads `.gp3/.gp4/.gp5/.gp/.gp7`.
2. The server parses it into a chart: string, fret, start beat, duration,
   techniques (H/P, slide, dead, bend).
3. The server also generates the MIDI backing from the chart.
4. The chart is stored and versioned; the editor opens it fully annotated.

### MIDI upload
1. The admin uploads `.mid/.midi`.
2. The server parses the notes and auto-maps pitches to string/fret as a first
   approximation.
3. The chart is stored; the editor is used to correct string/fret and add
   techniques.
4. The MIDI stays as the audio backing.

### Editor save
1. The admin edits notes, timing, string/fret and techniques.
2. The server validates the chart, regenerates the MIDI backing and bumps the
   song version.
3. Clients re-download the chart and the MIDI.

### Game
The client downloads:
- the **chart** for the tablature, techniques and scoring;
- the **MIDI** for the backing/audio (as today);
- stems or the single instrumental according to `audio_mode`.

The client builds `TabNote` from the chart. If a song has no chart (older
server), it falls back to the current MIDI parsing. The server can generate a
chart from every existing MIDI so no song is left behind.

## Scoring

The chart, not the MIDI, decides which notes are scoring targets
(`docs/TAB_NOTATION.md` has the glyph and semantics table):

- `hammer_on` / `pull_off`: the target pitch must sound at the target time; the
  attack may be softer than a picked note.
- `slide`: the source pitch at the start, the destination pitch by the end of
  the slide window.
- `dead`: **never a scoring target**. It stays in the chart and in the MIDI
  backing, but it is excluded from `notes_total`, `notes_played`, accuracy,
  perfect/good/miss counts, combo, score, XP, personal bests and rating; the
  target cursor skips it, practice advances past it and a duel ignores it for
  both sides. `completion_percent` divides by the scoring notes only, otherwise
  100% would be unreachable.

## File format (`ffchart`)

JSON, versioned. The public endpoint returns it with the song detail or as a
separate document; the admin endpoint returns the same shape plus editor
metadata.

```json
{
  "format": "ffchart",
  "revision": 3,
  "source": "guitar_pro",
  "tuning": [64, 59, 55, 50, 45, 40],
  "capo": 0,
  "tempo": 120,
  "time_signature": [4, 4],
  "tempo_changes": [{ "beat": 0, "bpm": 120 }],
  "time_signature_changes": [
    { "beat": 0, "numerator": 4, "denominator": 4 }
  ],
  "notes": [
    {
      "id": "n1",
      "string": 0,
      "fret": 3,
      "start_beat": 0.0,
      "duration_beats": 0.5,
      "velocity": 90,
      "technique": "hammer_on",
      "slide_direction": null,
      "slide_target_fret": null,
      "bend_semitones": 0.0,
      "bend_reach_beats": 0.0,
      "bend_release_semitones": 0.0,
      "bend_release_beats": 0.0,
      "dead": false,
      "tied": false
    }
  ]
}
```

Conventions:

- `string` 0 = high E, 5 = low E (same as `TabNote::stringIndex`).
- `fret` is still the written position for a dead note; `dead = true` renders X.
- `technique`: `none`, `hammer_on`, `pull_off`, `slide`, `dead`.
- `slide_direction`: `up` / `down`; `slide_target_fret` may be null for an
  open-ended slide.
- Bends reuse the existing `bend_semitones` / `bend_reach_beats` semantics:
  how far the string is bent (semitones) and when the peak is reached (beats
  from the note start). `bend_release_semitones` / `bend_release_beats` are
  additive: they describe the **return**, i.e. how many semitones come back down
  and when the release completes (beats from the note start). `0` means the
  bend is held to the end, which is what a chart without the fields means.
  Guitar Pro imports both: a GP3/4/5 bend point list gives the peak and the last
  point that comes back down; a GPIF bend stored as `origin = peak`,
  `destination = 0` gives a pre-bend plus its release (best-effort, documented in
  `guitar_pro.py`). The client draws two curves (up over the reach, back down
  over the release) labelled in GP quarter-tone notation.
- `tied = true` marks a **tie continuation** (Guitar Pro `NoteType.tie` /
  `<Tie destination="true">`). Guitar Pro prints a tie as the same fret written
  again joined by a tie arc, so the chart keeps that head with its own
  `start_beat`, `duration_beats`, `string`, `fret` and `velocity`. It is not a
  new attack: the client draws the arc from the previous note of the same string
  and pitch and leaves the tied note out of scoring (`TabNote::isTied()`), and
  the MIDI backing renders one note-on held to the end of the chain. Additive:
  an older client plays the head as a normal attack.
- `revision` increments on every editor save. The client caches by song version
  and chart revision.

## Editor sampler: how a technique sounds

The admin tab editor plays the chart itself (`GuitarSampler` in
`app/static/admin/admin-tab-editor.js`) — one sample per attack, pitch-shifted
with `playbackRate`. It mirrors the game (client 2.0.39):

| Technique | Sound |
|---|---|
| plain note | one attack, `playbackRate = 2^((midi - region.root)/12)` |
| tie (`tied: true`) | no attack; the chain head is held to the chain end |
| hammer-on / pull-off | softer attack (one strike on the pair) |
| dead note | the recorded X sample |
| bend | ramp to `2^(bend_semitones/12)` over `bend_reach_beats`, then hold (a pre-bend starts already at pitch) |
| slide | **one** source: it glides to `2^(interval/12)` by the end of the source note and holds |

Slide details, because they are easy to get wrong:

* The glided interval is measured to the **landing note's own pitch**
  (`noteMidi(destination) - noteMidi(source)`), not to
  `slide_target_fret - fret` — the two disagree when the landing is written on a
  different string/fret spelling. Without a landing note the fret difference is
  the fallback.
* The landing note — the next note on the same string whose fret equals
  `slide_target_fret`, within 8 beats — is **not struck**: the gliding source is
  the sound of that note too, and it is held through the landing's duration
  (`slidePairs()` in the same file). It stays in the data and in the tablature;
  only the attack is suppressed.
* A chain `5 -> 8 -> 10` stays two slides: a landing that is itself the source of
  the next slide keeps its attack, because that strike starts the next gesture.
* A slide never comes back down. Only a bend with `bend_release_semitones`
  returns to the written pitch (drawn as the release curve; the sampler keeps the
  bend-up gesture).
* Starting playback in the middle of a slide plays the landing normally: the
  suppressed attack is only skipped when its source is part of the same run.

## Compatibility

- Old clients keep downloading and parsing MIDI; they ignore the chart.
- New clients prefer the chart and fall back to MIDI when it is absent.
- The chart is additive; no existing field changes meaning.
- The chart endpoint respects the same song visibility rules as the detail and
  download endpoints (draft/test/published).

## First version scope

H/P, slide and dead note, plus the existing bend. Palm mute, vibrato,
harmonics, tapping and other notation techniques are reserved for a later
revision.
