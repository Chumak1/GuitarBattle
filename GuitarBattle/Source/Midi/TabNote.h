#pragma once

#include <JuceHeader.h>

struct TabNote
{
    int midiNote = 0;

    // 0 = 6-я струна (низкая E)
    // 5 = 1-я струна (высокая E)
    int stringIndex = 0;

    int fret = 0;

    // Suggested fretting-hand finger: 0=open string, 1=index, 2=middle, 3=ring, 4=pinky.
    int finger = 0;

    double startBeat = 0.0;
    double durationBeats = 0.0;

    // A bend written in the chart: the player starts on ``midiNote`` and pulls
    // the string up by this many semitones. 0 = a plain note. The value is the
    // peak upward bend found in the MIDI pitch-wheel data of the note, so a
    // half-step, a whole-step and a step-and-a-half bend all survive.
    double bendSemitones = 0.0;

    // How far into the note the bend reaches its target, in beats. Scoring
    // waits this long (plus a tolerance) for the pitch to arrive; 0 means the
    // bend was already at its peak when the note started (pre-bend).
    double bendReachBeats = 0.0;

    bool hasBend() const noexcept { return bendSemitones >= 0.5; }
};
