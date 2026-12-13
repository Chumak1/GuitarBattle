#pragma once

#include <JuceHeader.h>
#include <cmath>

/** Guitar technique of one tablature note (docs/TAB_NOTATION.md).
    Only the first-version techniques exist here; palm mute, vibrato,
    harmonics and tapping are deliberately absent until a later revision.
*/
enum class TabTechnique
{
    none,
    hammerOn,
    pullOff,
    slide,
    dead
};

/** Combined Guitar Pro effects on one note (docs/TAB_NOTATION.md). */
enum TabEffect : juce::uint32
{
    effectVibrato = 1u << 0,
    effectPalmMute = 1u << 1,
    effectLetRing = 1u << 2,
    effectStaccato = 1u << 3,
    effectAccent = 1u << 4,
    effectHeavyAccent = 1u << 5,
    effectGhost = 1u << 6,
    effectHarmonicNatural = 1u << 7,
    effectHarmonicArtificial = 1u << 8,
    effectHarmonicPinch = 1u << 9,
    effectTapping = 1u << 10,
    effectTrill = 1u << 11,
    effectTremolo = 1u << 12,
    effectGrace = 1u << 13
};

struct TabNote
{
    int midiNote = 0;

    // 0 = 6-я струна (низкая E)
    // 5 = 1-я струна (высокая E)
    int stringIndex = 0;

    int fret = 0;

    // A dead/muted note (Guitar Pro "X"): the chart has an attack but no
    // pitched note. It stays in the tablature and in the MIDI backing, but it
    // is never a scoring target (see isScoringNote()) — the game skips it, it
    // cannot break a combo and it is not counted in notes_total / accuracy.
    bool isMuted = false;

    //: Guitar Pro tie head: the note is written in the tab (with a tie arc to
    //: the previous same-pitch note) but it is not a new attack, so it never
    //: scores and the sampling does not re-strike it. Keeping it as a note is
    //: what makes the tablature match the GP file instead of one long note.
    bool isTied = false;

    // Chart technique. ``hammerOn`` / ``pullOff`` are written on the target
    // note only, exactly like Guitar Pro; ``slide`` connects this note with
    // the next chart note of the same string (or draws the short variant when
    // there is no destination).
    TabTechnique technique = TabTechnique::none;

    // Slide details: the destination fret when the chart stores one (-1 when
    // the slide is open-ended) and the visual direction. ``slideTargetMidi``
    // is the destination's sounding pitch in the chart's original tuning; it
    // survives the fit-to-player pass, which recomputes the fret on the new
    // string.
    int slideTargetFret = -1;
    int slideTargetMidi = -1;
    bool slideUp = true;

    //: Combined effects (vibrato, palm mute, harmonics, ...). A vibrato is one
    //: note with this flag, never several attacks.
    juce::uint32 effects = 0u;

    bool hasEffect(TabEffect effectFlag) const noexcept
    {
        return (effects & static_cast<juce::uint32> (effectFlag)) != 0u;
    }

    // Suggested fretting-hand finger: 0=open string, 1=index, 2=middle, 3=ring, 4=pinky.
    int finger = 0;

    double startBeat = 0.0;
    double durationBeats = 0.0;

    //: Length of the whole tie chain this note starts, in beats. The tablature
    //: draws the capsule to this point and the MIDI guitar sounds one attack
    //: held for it; 0 means "same as durationBeats" (a plain note).
    double playbackDurationBeats = 0.0;

    // A bend written in the chart: the player starts on ``midiNote`` and pulls
    // the string up by this many semitones. 0 = a plain note. The value is the
    // peak upward bend found in the MIDI pitch-wheel data of the note, so a
    // half-step, a whole-step and a step-and-a-half bend all survive.
    // A slide also fills this field with the distance to its destination so the
    // existing pitch-ramp scoring accepts the destination by the end of the
    // window; ``technique`` decides which glyph is drawn.
    double bendSemitones = 0.0;

    // How far into the note the bend reaches its target, in beats. Scoring
    // waits this long (plus a tolerance) for the pitch to arrive; 0 means the
    // bend was already at its peak when the note started (pre-bend).
    double bendReachBeats = 0.0;

    //: Release after the peak: how far the pitch comes back down (semitones)
    //: and when it has arrived (beats after the note start). 0 = the bend is
    //: held to the end of the note, so the tablature draws only the up curve.
    double bendReleaseSemitones = 0.0;
    double bendReleaseBeats = 0.0;

    bool hasBendRelease() const noexcept
    {
        return bendReleaseSemitones > 0.01
            && bendReleaseBeats > bendReachBeats + 0.01;
    }

    //: True for the note a slide arrives on: the pitch already glided there,
    //: so the synth must not strike it again.
    bool isSlideDestination = false;

    //: Exact glide for a slide, in semitones (destination pitch minus this
    //: note's pitch). Resolved on the message thread; 0 = use bendSemitones.
    double slidePitchSemitones = 0.0;

    bool isSlide() const noexcept { return technique == TabTechnique::slide; }

    bool isLegato() const noexcept
    {
        return technique == TabTechnique::hammerOn
            || technique == TabTechnique::pullOff;
    }

    /** A pitched pitch-ramp (bend up or a slide in either direction). */
    bool hasBend() const noexcept { return std::abs (bendSemitones) >= 0.5; }

    /** Whether this note is a scoring target.

        A dead note is chart decoration and audio only: excluding it here is
        what keeps ``notes_total``, accuracy, combo, XP and personal bests
        honest, and it is the single source of truth every counter uses.
    */
    bool isScoringNote() const noexcept
    {
        return ! isMuted && technique != TabTechnique::dead && ! isTied;
    }
};
