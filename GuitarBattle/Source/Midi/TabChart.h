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
    - the pitch of a note is computed from the **chart's own tuning** and capo,
      never from the player's saved tuning: the chart stores the tuning the song
      was written in, and ``MidiParser::fitChartToTuning`` later maps those
      sounding pitches onto the player's instrument;
    - a dead note keeps its fret for the tablature position and is marked
      ``isMuted``; it is never a scoring target;
    - a slide with a stored destination keeps both the destination fret and the
      destination pitch, so the fit pass can re-finger it on another string.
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

    inline juce::uint32 effectsFromArray (const juce::var& value)
    {
        juce::uint32 flags = 0u;
        const auto* items = value.getArray();
        if (items == nullptr)
            return flags;

        for (const auto& item : *items)
        {
            const auto name = item.toString().trim().toLowerCase();
            if (name == "vibrato") flags |= effectVibrato;
            else if (name == "palm_mute") flags |= effectPalmMute;
            else if (name == "let_ring") flags |= effectLetRing;
            else if (name == "staccato") flags |= effectStaccato;
            else if (name == "accent") flags |= effectAccent;
            else if (name == "heavy_accent") flags |= effectHeavyAccent;
            else if (name == "ghost") flags |= effectGhost;
            else if (name == "harmonic_natural") flags |= effectHarmonicNatural;
            else if (name == "harmonic_artificial") flags |= effectHarmonicArtificial;
            else if (name == "harmonic_pinch") flags |= effectHarmonicPinch;
            else if (name == "tapping") flags |= effectTapping;
            else if (name == "trill") flags |= effectTrill;
            else if (name == "tremolo") flags |= effectTremolo;
            else if (name == "grace") flags |= effectGrace;
        }
        return flags;
    }

    /** Short name of a low-E-first tuning, or "CUSTOM". */
    inline juce::String tuningName (const GuitarTuning::Tuning& tuning)
    {
        struct Preset
        {
            std::array<int, 6> notes;
            const char* name;
        };

        static const Preset presets[] =
        {
            { { 40, 45, 50, 55, 59, 64 }, "STANDARD" },
            { { 38, 45, 50, 55, 59, 64 }, "DROP D" },
            { { 39, 44, 49, 54, 58, 63 }, "Eb STANDARD" },
            { { 38, 43, 48, 53, 57, 62 }, "D STANDARD" },
            { { 38, 45, 50, 55, 57, 62 }, "DADGAD" },
            { { 38, 43, 50, 55, 59, 62 }, "OPEN G" },
            { { 38, 45, 50, 54, 57, 62 }, "OPEN D" },
            { { 40, 47, 52, 56, 59, 64 }, "OPEN E" },
        };

        if (tuning.count != 6)
            return "CUSTOM";

        for (const auto& preset : presets)
        {
            bool matches = true;

            for (int slot = 0; slot < 6; ++slot)
                if (tuning.notes[static_cast<size_t> (slot)]
                    != preset.notes[static_cast<size_t> (slot)])
                {
                    matches = false;
                    break;
                }

            if (matches)
                return preset.name;
        }

        return "CUSTOM";
    }

    /** Converts one chart note. ``chartOpen`` is high E first (chart order). */
    inline bool readNote (const juce::var& object,
                          const std::vector<int>& chartOpen,
                          int stringCount,
                          int capo,
                          TabNote& note)
    {
        if (! object.isObject())
            return false;

        const int chartString = static_cast<int> (object.getProperty ("string", 0));
        if (chartString < 0 || chartString >= stringCount
            || chartString >= static_cast<int> (chartOpen.size()))
            return false;

        const int fret = juce::jlimit (0, GuitarTuning::maxFretCount,
                                       static_cast<int> (object.getProperty ("fret", 0)));
        const int open = chartOpen[static_cast<size_t> (chartString)];

        // Chart order (0 = high E) -> TabNote order (0 = low E).
        const int slot = stringCount - 1 - chartString;

        note = {};
        note.stringIndex = slot;
        note.fret = fret;
        // The original sounding pitch: chart tuning + written fret + capo.
        // Fitting to the player's instrument happens later and only changes
        // the position, never the intended pitch unless no octave fits.
        note.midiNote = juce::jlimit (0, 127, open + fret + capo);
        note.startBeat = juce::jmax (0.0, static_cast<double> (object.getProperty ("start_beat", 0.0)));
        note.durationBeats = juce::jmax (0.01,
                                         static_cast<double> (object.getProperty ("duration_beats", 1.0)));
        note.technique = techniqueFromName (object.getProperty ("technique", juce::var()).toString());
        note.effects = effectsFromArray (object.getProperty ("effects", juce::var()));

        // Guitar Pro tie head: written in the tab, but not a new attack. It is
        // never a scoring target and the game does not strike it again.
        note.isTied = static_cast<bool> (object.getProperty ("tied", false));

        // Finger colour. A chart may store the Guitar Pro left-hand finger;
        // otherwise -1 marks "assign by hand position after the notes are
        // fitted to the player's instrument" (a fixed fret band was wrong).
        const int chartFinger = static_cast<int> (object.getProperty ("finger", -1));
        note.finger = (chartFinger >= 0 && chartFinger <= 4) ? chartFinger : -1;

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
        // Release after the peak: the tablature draws the way back down and
        // prints how much is released.
        note.bendReleaseSemitones = static_cast<double> (
            object.getProperty ("bend_release_semitones", 0.0));
        note.bendReleaseBeats = static_cast<double> (
            object.getProperty ("bend_release_beats", 0.0));

        if (note.technique == TabTechnique::slide)
        {
            const auto targetValue = object.getProperty ("slide_target_fret", juce::var());
            const int target = targetValue.isVoid() || targetValue.isUndefined()
                ? -1
                : static_cast<int> (targetValue);
            if (target >= 0 && target != fret)
            {
                note.slideTargetFret = target;
                note.slideTargetMidi = juce::jlimit (0, 127, open + target + capo);
                note.bendSemitones = static_cast<double> (target - fret);
                // A slide is never a pre-bend: the attack sounds at the written
                // note and the destination must arrive later.
                note.bendReachBeats = juce::jmax (0.05, note.durationBeats);
            }
            else if (target >= 0)
            {
                // A "slide" whose destination is the same fret of the same
                // string moves nowhere. An over-eager import can produce these
                // from the next repeated note; drawing them would add a slide
                // glyph Guitar Pro does not show, so the note stays plain.
                note.technique = TabTechnique::none;
                note.slideTargetFret = -1;
                note.slideTargetMidi = -1;
                note.bendSemitones = 0.0;
                note.bendReachBeats = 0.0;
            }
            else
            {
                note.slideTargetFret = -1;
                note.slideTargetMidi = -1;
                note.bendSemitones = 0.0;
                note.bendReachBeats = 0.0;
            }

            note.slideUp = ! (object.getProperty ("slide_direction", juce::var())
                                  .toString().equalsIgnoreCase ("down"));
            return true;
        }

        return true;
    }

    struct AudioVolumes
    {
        // -1 = not set in the chart, keep the player's current fader.
        float drums = -1.0f;
        float bass = -1.0f;
        float guitar = -1.0f;
        float others = -1.0f;
        float instrumental = -1.0f;
    };

    struct AudioOffsets
    {
        // Start offset of each recorded lane in beats; 0 = at the chart start.
        double drums = 0.0;
        double bass = 0.0;
        double guitar = 0.0;
        double others = 0.0;
        double instrumental = 0.0;
    };

    struct Document
    {
        std::vector<TabNote> notes;
        //: "guitar_pro" or "midi". A MIDI chart carries no written string: the
        //: server seeds every note with string 0, so the client must map the
        //: pitch to a position instead of trusting the stored string.
        juce::String source;
        double bpm = 0.0;
        int numerator = 0;
        int denominator = 0;
        int capo = 0;
        //: Song length in beats including an outro with no notes (0 when the
        //: chart does not declare one; the notes then define the length).
        double totalBeats = 0.0;
        AudioVolumes audioVolumes;
        AudioOffsets audioOffsets;
        //: Original tuning in the client layout (0 = low E), i.e. the tuning
        //: the song was written in. The tablature/scoring are fitted to the
        //: player's tuning after parsing.
        GuitarTuning::Tuning tuning;
        //: "DROP D", "DADGAD", "CUSTOM", ...
        juce::String tuningName;
        //: "DROP D (D A D G B E)" or "STANDARD (E A D G B E) / CAPO 2".
        juce::String originalLabel;
        //: Old name kept for callers that only need the six note names.
        juce::String tuningLabel;

        bool isValid() const noexcept { return ! notes.empty(); }
    };

    /** Parses the whole chart document. Returns an empty document when the
        payload is not a chart: the caller then falls back to the MIDI parser,
        which is what an older server without charts produces. */
    inline Document parse (const juce::var& document,
                           const GuitarTuning::Tuning& playerTuning)
    {
        juce::ignoreUnused (playerTuning);
        Document result;

        if (! document.isObject()
            || document.getProperty ("format", juce::var()).toString() != "ffchart")
            return result;

        result.source = document.getProperty ("source", juce::var()).toString();

        const auto chartTuning = readTuning (document);
        // A chart is always a six-string tablature; wider instruments get the
        // fitted mapping, not a wider chart.
        if (chartTuning.size() != 6u)
            return result;

        const int stringCount = 6;
        result.capo = juce::jlimit (0, 12, static_cast<int> (document.getProperty ("capo", 0)));
        result.bpm = static_cast<double> (document.getProperty ("tempo", 0.0));
        result.totalBeats = juce::jmax (
            0.0, static_cast<double> (document.getProperty ("total_beats", 0.0)));

        // Per-role initial mix. Missing entries stay -1 (keep the player's
        // current fader); the MIDI GTR synth is not part of this map.
        if (const auto volumes = document.getProperty ("audio_volumes", juce::var());
            volumes.isObject())
        {
            const auto read = [&volumes] (const char* role) -> float
            {
                const auto value = volumes.getProperty (role, juce::var());
                if (value.isVoid() || value.isUndefined())
                    return -1.0f;
                return juce::jlimit (0.0f, 1.0f, static_cast<float> (static_cast<double> (value)));
            };

            result.audioVolumes = { read ("drums"), read ("bass"),
                                    read ("guitar"), read ("others"),
                                    read ("instrumental") };
        }

        // Per-role start offsets in beats (-64..64). Missing = 0. A negative
        // value means the audio starts before chart beat 0: beat 0 enters the
        // buffer at |offset| beats.
        if (const auto offsets = document.getProperty ("audio_offsets", juce::var());
            offsets.isObject())
        {
            const auto readOffset = [&offsets] (const char* role) -> double
            {
                const auto value = offsets.getProperty (role, juce::var());
                if (value.isVoid() || value.isUndefined())
                    return 0.0;
                return juce::jlimit (-64.0, 64.0, static_cast<double> (value));
            };

            result.audioOffsets = { readOffset ("drums"), readOffset ("bass"),
                                    readOffset ("guitar"), readOffset ("others"),
                                    readOffset ("instrumental") };
        }

        if (const auto* signature = document.getProperty ("time_signature", juce::var()).getArray())
        {
            if (signature->size() >= 2)
            {
                result.numerator = static_cast<int> ((*signature)[0]);
                result.denominator = static_cast<int> ((*signature)[1]);
            }
        }

        // The chart tuning becomes the client tuning, low E first. A chart slot
        // the player marked empty simply maps onto the same slot here; the fit
        // pass moves those notes to a playable string.
        result.tuning = GuitarTuning::standardTuning();
        result.tuning.count = stringCount;
        for (int slot = 0; slot < stringCount; ++slot)
        {
            const int chartIndex = stringCount - 1 - slot;
            result.tuning.notes[static_cast<size_t> (slot)] =
                chartTuning[static_cast<size_t> (chartIndex)];
        }
        result.tuning.fretCount = GuitarTuning::defaultFretCount;
        result.tuningName = tuningName (result.tuning);

        juce::StringArray names;
        for (int slot = 0; slot < stringCount; ++slot)
            names.add (GuitarTuning::noteName (result.tuning.notes[static_cast<size_t> (slot)],
                                               false));
        result.tuningLabel = names.joinIntoString (" ");
        result.originalLabel = result.tuningName + " (" + result.tuningLabel + ")";
        if (result.capo > 0)
            result.originalLabel << " / CAPO " << result.capo;

        if (const auto* notes = document.getProperty ("notes", juce::var()).getArray())
        {
            result.notes.reserve (static_cast<size_t> (notes->size()));

            for (const auto& object : *notes)
            {
                TabNote note;
                if (readNote (object, chartTuning, stringCount, result.capo, note))
                    result.notes.push_back (note);
            }
        }

        std::stable_sort (result.notes.begin(), result.notes.end(),
                          [] (const TabNote& a, const TabNote& b)
                          {
                              return a.startBeat < b.startBeat;
                          });

        return result;
    }

    /** Assigns a sensible fretting finger to every note that did not carry an
        explicit Guitar Pro finger (-1). The hand sits in a four-fret window
        with the index finger on ``anchorFret``; the finger is the fret's offset
        inside that window. Open strings stay open.

        The hand only moves when a fret really leaves the window:
        - down -> the index takes the note;
        - a leap of four frets (index to pinky stretch, e.g. 15 -> 19) keeps
          the hand and lands on the pinky, which is how such a leap is played;
        - a larger leap moves the hand and lands on the ring, a step up on the
          pinky. The old code re-anchored on every out-of-window note
          (``fret - 1``), so 15 and 19 both got the middle finger and leaps
          looked unplayable.
    */
    inline void assignFingers (std::vector<TabNote>& notes)
    {
        int anchorFret = 1;
        bool anchorSet = false;
        int previousFret = 0;

        for (auto& note : notes)
        {
            if (note.finger >= 0 && note.finger <= 4)
                continue;

            if (note.fret <= 0)
            {
                note.finger = 0;
                previousFret = 0;
                continue;
            }

            if (! anchorSet)
            {
                anchorFret = note.fret;
                anchorSet = true;
            }
            else if (note.fret < anchorFret)
            {
                anchorFret = note.fret; // move the hand down to the index
            }
            else if (note.fret > anchorFret + 3)
            {
                // A four-fret stretch (15 -> 19) is played with the pinky
                // without moving the hand; anything wider shifts the position.
                if (note.fret != anchorFret + 4
                    || previousFret >= anchorFret + 3)
                {
                    const bool stepUp = previousFret >= anchorFret + 3;
                    anchorFret = juce::jmax (1, note.fret - (stepUp ? 3 : 2));
                }
            }

            note.finger = juce::jlimit (1, 4, note.fret - anchorFret + 1);
            previousFret = note.fret;
        }
    }
}
