#pragma once

#include <JuceHeader.h>
#include <algorithm>
#include <array>
#include <vector>

#include "TabMapper.h"
#include "TabNote.h"

/** Parses the server song chart (``ffchart``) into the gameplay notes.

    The chart is the source of truth for tabs, techniques and scoring; the MIDI
    file stays the audio backing (docs/SONG_CHART.md). This reader is the only
    place the client maps the chart model onto ``TabNote``:

    - chart ``string`` is 0 = high E .. 5 = low E, while ``TabNote::stringIndex``
      is 0 = low E .. 5 = high E, so the index is ``5 - string``;
    - a dead note keeps its fret for the tablature position and is marked
      ``isMuted``; it is never a scoring target;
    - a slide with a stored destination fills ``bendSemitones`` with the
      interval so the existing pitch-ramp scoring accepts the destination by
      the end of the window. ``technique`` decides which glyph is drawn, so a
      slide never renders as a bend arrow.
*/
namespace TabChart
{
    /** Open strings of the chart document, high E first. */
    inline std::vector<int> readTuning (const juce::var& document)
    {
        std::vector<int> result;
        if (const auto* values = document.getProperty ("tuning", juce::var()).getArray())
        {
            for (const auto& value : *values)
            {
                const int pitch = static_cast<int> (value);
                if (pitch < 0 || pitch > 127)
                    return {};
                result.push_back (pitch);
            }
        }

        return result;
    }

    inline TabTechnique techniqueFromName (const juce::String& name)
    {
        const auto lowered = name.trim().toLowerCase();

        if (lowered == "hammer_on")  return TabTechnique::hammerOn;
        if (lowered == "pull_off")   return TabTechnique::pullOff;
        if (lowered == "slide")      return TabTechnique::slide;
        if (lowered == "dead")       return TabTechnique::dead;

        return TabTechnique::none;
    }

    /** Converts one chart note. ``openStrings`` is low E first (client order). */
    inline bool readNote (const juce::var& object,
                          const std::array<int, GuitarTuning::maxStrings>& openStrings,
                          int stringCount,
                          int capo,
                          TabNote& note)
    {
        if (! object.isObject())
            return false;

        const int chartString = static_cast<int> (object.getProperty ("string", 0));
        if (chartString < 0 || chartString >= stringCount)
            return false;

        // Chart order (0 = high E) -> TabNote order (0 = low E).
        const int slot = juce::jlimit (0, stringCount - 1, stringCount - 1 - chartString);

        const int fret = juce::jlimit (0, GuitarTuning::maxFretCount,
                                       static_cast<int> (object.getProperty ("fret", 0)));
        const int open = openStrings[static_cast<size_t> (slot)];
        const int openForPitch = open == GuitarTuning::emptyNote ? 60 : open;

        note = {};
        note.stringIndex = slot;
        note.fret = fret;
        note.midiNote = juce::jlimit (0, 127, openForPitch + fret + capo);
        note.startBeat = juce::jmax (0.0, static_cast<double> (object.getProperty ("start_beat", 0.0)));
        note.durationBeats = juce::jmax (0.01,
                                         static_cast<double> (object.getProperty ("duration_beats", 1.0)));
        note.technique = techniqueFromName (object.getProperty ("technique", juce::var()).toString());

        const bool dead = static_cast<bool> (object.getProperty ("dead", false))
            || note.technique == TabTechnique::dead;
        if (dead)
        {
            note.isMuted = true;
            note.technique = TabTechnique::dead;
            note.bendSemitones = 0.0;
            note.bendReachBeats = 0.0;
            return true;
        }

        note.bendSemitones = static_cast<double> (object.getProperty ("bend_semitones", 0.0));
        note.bendReachBeats = static_cast<double> (object.getProperty ("bend_reach_beats", 0.0));

        if (note.technique == TabTechnique::slide)
        {
            const auto targetValue = object.getProperty ("slide_target_fret", juce::var());
            const int target = targetValue.isVoid() || targetValue.isUndefined()
                ? -1
                : static_cast<int> (targetValue);
            if (target >= 0 && target != fret)
            {
                note.slideTargetFret = target;
                note.bendSemitones = static_cast<double> (target - fret);
                // A slide is never a pre-bend: the attack sounds at the written
                // note and the destination must arrive later.
                note.bendReachBeats = juce::jmax (0.05, note.durationBeats);
            }
            else
            {
                note.slideTargetFret = -1;
                note.bendSemitones = 0.0;
                note.bendReachBeats = 0.0;
            }

            note.slideUp = ! (object.getProperty ("slide_direction", juce::var())
                                  .toString().equalsIgnoreCase ("down"));
            note.finger = 1;
            return true;
        }

        // A legato target is usually played by the finger that already holds
        // the string, so the tablature colours it like a fretted note.
        note.finger = note.technique == TabTechnique::none
            ? (fret > 0 ? 1 : 0)
            : 1;
        return true;
    }

    struct Document
    {
        std::vector<TabNote> notes;
        double bpm = 0.0;
        int numerator = 0;
        int denominator = 0;
        int capo = 0;
        juce::String tuningLabel;

        bool isValid() const noexcept { return ! notes.empty(); }
    };

    /** Parses the whole chart document. Returns an empty document when the
        payload is not a chart: the caller then falls back to the MIDI parser,
        which is what an older server without charts produces. */
    inline Document parse (const juce::var& document,
                           const GuitarTuning::Tuning& tuning)
    {
        Document result;

        if (! document.isObject()
            || document.getProperty ("format", juce::var()).toString() != "ffchart")
            return result;

        const auto chartTuning = readTuning (document);
        if (chartTuning.size() != static_cast<size_t> (GuitarTuning::maxStrings))
            return result;

        // Prefer the player's own tuning for the open strings (the chart is
        // written for standard guitar; an active custom tuning keeps the frets
        // and moves the pitches), and fall back to the chart's tuning when the
        // player marked a slot as empty.
        const int chartStringCount = static_cast<int> (chartTuning.size());
        std::array<int, GuitarTuning::maxStrings> openStrings {};
        for (int slot = 0; slot < GuitarTuning::maxStrings; ++slot)
        {
            const int chartIndex = chartStringCount - 1 - slot;
            const int chartOpen = chartIndex >= 0
                ? chartTuning[static_cast<size_t> (chartIndex)]
                : GuitarTuning::emptyNote;
            const int playerOpen = tuning.notes[static_cast<size_t> (slot)];

            openStrings[static_cast<size_t> (slot)] =
                GuitarTuning::isActive (tuning, slot) ? playerOpen : chartOpen;
        }

        // The first chart version is a six-string tablature. Extra strings of a
        // wider instrument keep their own (unused) slots.
        const int stringCount = 6;
        result.capo = juce::jlimit (0, 12, static_cast<int> (document.getProperty ("capo", 0)));
        result.bpm = static_cast<double> (document.getProperty ("tempo", 0.0));

        if (const auto* signature = document.getProperty ("time_signature", juce::var()).getArray())
        {
            if (signature->size() >= 2)
            {
                result.numerator = static_cast<int> ((*signature)[0]);
                result.denominator = static_cast<int> ((*signature)[1]);
            }
        }

        if (const auto* notes = document.getProperty ("notes", juce::var()).getArray())
        {
            result.notes.reserve (static_cast<size_t> (notes->size()));

            for (const auto& object : *notes)
            {
                TabNote note;
                if (readNote (object, openStrings, stringCount, result.capo, note))
                    result.notes.push_back (note);
            }
        }

        std::stable_sort (result.notes.begin(), result.notes.end(),
                          [] (const TabNote& a, const TabNote& b)
                          {
                              return a.startBeat < b.startBeat;
                          });

        juce::StringArray names;
        for (const int value : chartTuning)
            names.add (GuitarTuning::noteName (value, false));
        result.tuningLabel = names.joinIntoString (" ");

        return result;
    }
}
