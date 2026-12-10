#pragma once

#include <JuceHeader.h>
#include "TabNote.h"
#include "TabMapper.h"

class MidiParser
{
public:
    //: ``tuning`` decides which strings may receive notes: a slot marked as
    //: empty is skipped, and a note that fits nowhere else is dropped instead
    //: of being forced onto the unused string.
    static bool loadMidi(
        const juce::File& file,
        std::vector<TabNote>& outputNotes,
        const GuitarTuning::Tuning& tuning = GuitarTuning::standardTuning());

    /** Re-fingers an existing chart on the player's instrument.

        Used by the chart path: the chart stores the tuning the song was written
        in, so its ``midiNote`` values are the original sounding pitches. This
        keeps the melody's contour (one octave offset for the whole chart),
        maps every note to a string/fret on ``tuning`` (6/7/8 strings, empty
        slots skipped) and drops only notes that no octave can reach. Slide
        destinations are recomputed on the new string; ``isMuted`` dead notes
        stay dead and therefore out of scoring.

        This is the same transformation the MIDI path applies in
        :func:`loadMidi`, exposed so both paths place notes identically.
    */
    static void fitChartToTuning(
        std::vector<TabNote>& notes,
        const GuitarTuning::Tuning& tuning);

private:
    static void processTrack(
        const juce::MidiMessageSequence& sequence,
        double ticksPerQuarterNote,
        std::vector<TabNote>& outputNotes);
};
