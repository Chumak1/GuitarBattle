#include <functional>
#include <array>
#include "MidiParser.h"

namespace
{
    /** Fret that sounds ``midiNote`` on ``slot``, or -1 when the string cannot
        play it inside the selected neck. */
    int fretOnString(int midiNote, int slot, const GuitarTuning::Tuning& tuning)
    {
        if (! GuitarTuning::isActive(tuning, slot))
            return -1;

        const int fret = midiNote
            - tuning.notes[static_cast<size_t>(slot)];

        return (fret >= 0 && fret <= GuitarTuning::fretLimit(tuning))
            ? fret : -1;
    }

    /** Moves the whole chart to the selected instrument, keeping the melody.

        A melody is a line of intervals: shifting every note by the same number
        of octaves keeps every up and down step intact, while changing single
        notes breaks them. So the offset that plays the most notes as written
        wins; only the notes that still do not fit are moved individually, and
        a note that has no playable octave at all is dropped.

        ``preservePositions`` is the chart path: a note keeps the string Guitar
        Pro wrote it on whenever that string can sound the same pitch on the
        player's instrument, and only the fret is recomputed for the selected
        tuning. That is what makes the in-game tablature match the Guitar Pro
        export instead of collapsing every melody note onto the highest string.
        The MIDI path leaves it off, because MIDI holds no written position and
        the parser chooses one from the pitch.

        Slide destinations are resolved before the pass (by original string and
        sounding pitch) and recomputed on the new string afterwards, so a slide
        that changes string keeps a usable destination fret.
    */
    void fitChartToInstrument(std::vector<TabNote>& notes,
                              const GuitarTuning::Tuning& tuning,
                              bool preservePositions)
    {
        if (notes.empty())
            return;

        // Resolve each slide destination by the original string + original
        // sounding pitch, before the notes are re-fingered.
        std::vector<int> slideTargets(notes.size(), -1);
        for (size_t i = 0; i < notes.size(); ++i)
        {
            if (! notes[i].isSlide() || notes[i].slideTargetMidi < 0)
                continue;

            for (size_t j = i + 1; j < notes.size(); ++j)
            {
                if (notes[j].startBeat - notes[i].startBeat > 8.0)
                    break;

                if (notes[j].stringIndex == notes[i].stringIndex
                    && notes[j].midiNote == notes[i].slideTargetMidi)
                {
                    slideTargets[i] = static_cast<int> (j);
                    break;
                }
            }
        }

        // The chart is always written for six strings (high E first); a player
        // with seven or eight strings has the extra low strings in front, so
        // the chart's low E is slot 1 or 2 on that instrument.
        const int slotShift = preservePositions
            ? juce::jmax(0, tuning.count - 6)
            : 0;

        int bestOffset = 0;

        if (preservePositions)
        {
            // Choose the octave that keeps the largest number of *written*
            // positions playable. For a guitar chart on a guitar this is 0,
            // so every string/fret from Guitar Pro survives untouched.
            int bestPlayable = -1;

            for (const int offset : { 0, -12, 12, -24, 24, -36, 36, -48, 48 })
            {
                int playable = 0;

                for (const auto& note : notes)
                {
                    const int shifted = note.midiNote + offset;

                    if (shifted < 0 || shifted > 127)
                        continue;

                    if (fretOnString(shifted,
                                     note.stringIndex + slotShift,
                                     tuning) >= 0)
                        ++playable;
                }

                if (playable > bestPlayable)
                {
                    bestPlayable = playable;
                    bestOffset = offset;
                }
            }
        }
        else
        {
            bestOffset = TabMapper::bestChartOctaveOffset(notes, tuning);
        }

        std::vector<int> newIndex(notes.size(), -1);
        size_t writeIndex = 0;

        for (size_t i = 0; i < notes.size(); ++i)
        {
            TabNote note = notes[i];
            int midiNote = juce::jlimit(0, 127, notes[i].midiNote + bestOffset);

            int stringIndex = preservePositions ? note.stringIndex + slotShift : -1;
            int fret = preservePositions ? fretOnString(midiNote, stringIndex, tuning)
                                         : -1;

            if (fret < 0 && preservePositions)
            {
                // The written string cannot sound the pitch on this
                // instrument (different tuning, shorter neck or an unused
                // slot): take the closest string that can. The written string
                // still wins whenever it works, which is the common case.
                for (int distance = 1; distance < tuning.count && fret < 0; ++distance)
                {
                    for (const int candidate : { stringIndex + distance,
                                                 stringIndex - distance })
                    {
                        fret = fretOnString(midiNote, candidate, tuning);

                        if (fret >= 0)
                        {
                            stringIndex = candidate;
                            break;
                        }
                    }
                }
            }

            if (fret < 0)
            {
                // Last resort: a note that the chosen octave still cannot play
                // is shifted on its own (down first, then up).
                int fittedNote = midiNote;
                int fittedString = 0;
                int fittedFret = 0;

                if (! TabMapper::fitNoteToPosition(midiNote,
                                                   tuning,
                                                   fittedNote,
                                                   fittedString,
                                                   fittedFret))
                    continue; // no octave of this note exists on the instrument

                midiNote = fittedNote;
                stringIndex = fittedString;
                fret = fittedFret;
            }

            note.midiNote = midiNote;
            note.stringIndex = stringIndex;
            note.fret = fret;
            newIndex[i] = static_cast<int> (writeIndex);
            notes[writeIndex++] = note;
        }

        notes.resize(writeIndex);

        // Recompute slide destinations on the fitted positions. When the
        // destination moved to another string, keep the gesture but place the
        // target fret on the source string if that pitch is reachable.
        for (size_t i = 0; i < notes.size(); ++i)
        {
            if (! notes[i].isSlide())
                continue;

            const int targetIndex = slideTargets[i] >= 0
                ? newIndex[static_cast<size_t> (slideTargets[i])]
                : -1;
            const int sourceString = notes[i].stringIndex;

            if (targetIndex >= 0
                && notes[static_cast<size_t> (targetIndex)].stringIndex == sourceString)
            {
                notes[i].slideTargetFret =
                    notes[static_cast<size_t> (targetIndex)].fret;
            }
            else if (notes[i].slideTargetMidi >= 0
                     && GuitarTuning::isActive(tuning, sourceString))
            {
                const int open = tuning.notes[static_cast<size_t> (sourceString)];
                const int fret = notes[i].slideTargetMidi
                    - open
                    - (notes[i].midiNote - (open + notes[i].fret));
                notes[i].slideTargetFret =
                    (fret >= 0 && fret <= GuitarTuning::fretLimit(tuning))
                        ? fret
                        : -1;
            }
            else
            {
                notes[i].slideTargetFret = -1;
            }

            if (notes[i].slideTargetFret >= 0
                && notes[i].slideTargetFret != notes[i].fret)
            {
                notes[i].bendSemitones =
                    static_cast<double> (notes[i].slideTargetFret - notes[i].fret);
                notes[i].bendReachBeats = juce::jmax(0.05, notes[i].durationBeats);
                notes[i].slideUp = notes[i].slideTargetFret > notes[i].fret;
            }
            else
            {
                // Open-ended slide: no pitch ramp, the short slash glyph stays.
                notes[i].slideTargetFret = -1;
                notes[i].bendSemitones = 0.0;
                notes[i].bendReachBeats = 0.0;
            }
        }
    }
}

bool MidiParser::loadMidi(
    const juce::File& file,
    std::vector<TabNote>& outputNotes,
    const GuitarTuning::Tuning& tuning)
{
    outputNotes.clear();

    if (!file.existsAsFile())
    {
        DBG("MIDI file not found: " + file.getFullPathName());
        return false;
    }

    juce::FileInputStream input(file);

    if (!input.openedOk())
    {
        DBG("Could not open MIDI file: " + file.getFullPathName());
        return false;
    }

    juce::MidiFile midiFile;

    if (!midiFile.readFrom(input))
    {
        DBG("Could not read MIDI file.");
        return false;
    }

    DBG("MIDI loaded: " + file.getFileName());

    DBG("Number of tracks: "
        + juce::String(midiFile.getNumTracks()));

    DBG("Time format: "
        + juce::String(midiFile.getTimeFormat()));

    for (int trackIndex = 0;
        trackIndex < midiFile.getNumTracks();
        ++trackIndex)
    {
        const auto* track =
            midiFile.getTrack(trackIndex);

        if (track == nullptr)
            continue;

        processTrack(
            *track,
            static_cast<double>(
                midiFile.getTimeFormat()),
            outputNotes);
    }

    std::sort(
        outputNotes.begin(),
        outputNotes.end(),
        [](const TabNote& a, const TabNote& b)
        {
            return a.startBeat < b.startBeat;
        });

    // Pick the chart-wide octave before any note is placed, so the melody
    // keeps its contour as long as possible. MIDI has no written string, so
    // the parser derives the position from the pitch.
    fitChartToInstrument(outputNotes, tuning, false);

    // Optimise complete phrases for a stable left-hand position and practical
    // fingering. Each candidate includes a string, fret, hand position (index
    // finger fret), and the finger used. A hand position spans four frets.
    struct PositionCandidate
    {
        int stringIndex = 0; // 0 = 6th (low E), 5 = 1st (high E)
        int fret = 0;
        int handPosition = 1;
        int finger = 0; // 0=open string, 1=index, 2=middle, 3=ring, 4=pinky
        int preferenceCost = 0;
    };

    const size_t noteCount = outputNotes.size();
    std::vector<std::vector<PositionCandidate>> candidates(noteCount);

    for (size_t i = 0; i < noteCount; ++i)
    {
        const auto& note = outputNotes[i];
        const int fretLimit = GuitarTuning::fretLimit(tuning);

        auto addCandidatesForMaxFret = [&](int maxFret)
        {
            for (int stringIndex = 0; stringIndex < tuning.count; ++stringIndex)
            {
                // A string the player marked as empty is not part of the
                // instrument: no candidate may land on it.
                if (! GuitarTuning::isActive(tuning, stringIndex))
                    continue;

                const int fret = note.midiNote
                    - tuning.notes[static_cast<size_t>(stringIndex)];
                if (fret < 0 || fret > maxFret)
                    continue;

                // The hand frame must reach the highest allowed fret: a
                // 36-fret neck would otherwise leave notes above fret 24 with
                // no candidate at all.
                for (int handPosition = 1;
                     handPosition <= juce::jmax(12, maxFret);
                     ++handPosition)
            {
                int finger = 0;
                if (fret > 0)
                {
                    // Four-fret hand frame: index, middle, ring, pinky.
                    if (fret < handPosition || fret > handPosition + 3)
                        continue;
                    finger = fret - handPosition + 1;
                }

                    // Prefer positions at or below fret 12. Frets 13-15 remain
                    // available when needed, but are less desirable than a lower
                    // playable position on another string.
                    const int highFretPenalty = std::max(0, fret - 12) * 18;
                    const int stringPenalty = stringIndex == note.stringIndex ? 0 : 3;
                    candidates[i].push_back({ stringIndex, fret, handPosition, finger,
                                              stringPenalty + highFretPenalty });
                }
            }
        };

        // First try a comfortable range (0-15). Only notes that cannot be played
        // in that range get a wider fallback, so unusually high notes still work.
        addCandidatesForMaxFret(juce::jmin(15, fretLimit));
        if (candidates[i].empty())
            addCandidatesForMaxFret(fretLimit);

        // Safety net: never hand the optimiser an empty column, otherwise its
        // back-tracking reads candidate 0 of a note that has none.
        if (candidates[i].empty())
            candidates[i].push_back({ note.stringIndex,
                                      note.fret,
                                      juce::jmax(1, note.fret - 3),
                                      0,
                                      0 });
    }

    if (noteCount > 0)
    {
        constexpr int impossibleCost = 100000000;
        std::vector<std::vector<int>> costs(noteCount);
        std::vector<std::vector<int>> previousCandidate(noteCount);

        for (size_t i = 0; i < noteCount; ++i)
        {
            costs[i].assign(candidates[i].size(), impossibleCost);
            previousCandidate[i].assign(candidates[i].size(), -1);

            for (size_t currentIndex = 0; currentIndex < candidates[i].size(); ++currentIndex)
            {
                const auto& current = candidates[i][currentIndex];
                if (i == 0)
                {
                    costs[i][currentIndex] = current.preferenceCost;
                    continue;
                }

                for (size_t previousIndex = 0; previousIndex < candidates[i - 1].size(); ++previousIndex)
                {
                    if (costs[i - 1][previousIndex] >= impossibleCost)
                        continue;

                    const auto& previous = candidates[i - 1][previousIndex];
                    const int handShift = std::abs(current.handPosition - previous.handPosition);
                    const int stringShift = std::abs(current.stringIndex - previous.stringIndex);
                    int transitionCost = handShift * 24 + stringShift * 2 + current.preferenceCost;

                    // Avoid repeated long runs that force the hand to crawl up/down the neck.
                    if (handShift > 1)
                        transitionCost += 30 + handShift * 12;

                    // Crossing strings on the same fret with the same finger is
                    // possible, but usually less fluid than an alternate fingering.
                    if (current.stringIndex != previous.stringIndex &&
                        current.fret == previous.fret && current.finger != 0 &&
                        current.finger == previous.finger)
                        transitionCost += 14;

                    // Avoid using the same fretting finger on consecutive notes
                    // when another practical fingering is available. Repeating a
                    // finger can be valid, so this is a preference rather than a
                    // hard constraint.
                    if (previous.finger != 0 && current.finger != 0 &&
                        previous.finger == current.finger)
                    {
                        transitionCost += 13;

                        // Repeating the same finger while crossing strings is
                        // especially awkward unless the phrase clearly benefits
                        // from a small barre-like movement.
                        if (previous.stringIndex != current.stringIndex)
                            transitionCost += 9;

                        // Repeating a finger on the same string for a different
                        // fret often means sliding it; prefer another finger when
                        // the hand can remain in the same four-fret frame.
                        if (previous.stringIndex == current.stringIndex &&
                            previous.fret != current.fret && handShift == 0)
                            transitionCost += 5;
                    }

                    // Prefer changing fingers for adjacent notes when the hand
                    // remains in position. This avoids long runs such as index,
                    // index, index, index when a nearby finger can take over.
                    if (previous.finger != 0 && current.finger != 0 &&
                        previous.finger != current.finger && handShift <= 1)
                        transitionCost -= 2;

                    // After the pinky, favour returning toward the index or middle
                    // finger if that does not cause a large hand shift.
                    if (previous.finger == 4 &&
                        (current.finger == 1 || current.finger == 2) &&
                        handShift <= 1)
                        transitionCost -= 4;

                    const int totalCost = costs[i - 1][previousIndex] + transitionCost;
                    if (totalCost < costs[i][currentIndex])
                    {
                        costs[i][currentIndex] = totalCost;
                        previousCandidate[i][currentIndex] = static_cast<int>(previousIndex);
                    }
                }
            }
        }

        size_t bestIndex = 0;
        for (size_t i = 1; i < costs.back().size(); ++i)
            if (costs.back()[i] < costs.back()[bestIndex])
                bestIndex = i;

        for (size_t reverseIndex = noteCount; reverseIndex-- > 0;)
        {
            const auto& selected = candidates[reverseIndex][bestIndex];
            outputNotes[reverseIndex].stringIndex = selected.stringIndex;
            outputNotes[reverseIndex].fret = selected.fret;
            outputNotes[reverseIndex].finger = selected.finger;

            if (reverseIndex > 0)
            {
                const int previousIndex = previousCandidate[reverseIndex][bestIndex];
                bestIndex = previousIndex >= 0 ? static_cast<size_t>(previousIndex) : 0;
            }
        }
    }

    // Chord-song voicing: treat notes at the same beat as one shape instead
    // of optimising every note independently. This branch is intentionally
    // limited to Chords.mid; the existing solo fingering optimiser is untouched.
    if (file.getFileName().equalsIgnoreCase("Chords.mid"))
    {
        // The chord voicing helper only needs the four lowest slots; an
        // instrument with fewer strings keeps its own notes there and the
        // empty slots stay marked as empty.
        std::array<int, 4> chordOpenStrings {};

        for (int slot = 0; slot < 4; ++slot)
            chordOpenStrings[static_cast<size_t>(slot)] =
                slot < tuning.count ? tuning.notes[static_cast<size_t>(slot)]
                                    : GuitarTuning::emptyNote;
        double previousRootFret = -1.0;
        size_t groupBegin = 0;

        while (groupBegin < outputNotes.size())
        {
            size_t groupEnd = groupBegin + 1;
            while (groupEnd < outputNotes.size() &&
                   std::abs(outputNotes[groupEnd].startBeat - outputNotes[groupBegin].startBeat) < 0.001)
                ++groupEnd;

            const size_t groupSize = groupEnd - groupBegin;
            if (groupSize >= 2 && groupSize <= 4)
            {
                std::vector<size_t> order;
                for (size_t i = groupBegin; i < groupEnd; ++i)
                    order.push_back(i);
                std::sort(order.begin(), order.end(), [&](size_t a, size_t b)
                {
                    return outputNotes[a].midiNote < outputNotes[b].midiNote;
                });

                struct ChordChoice { int stringIndex = 0; int fret = 0; };
                std::vector<ChordChoice> current(groupSize), best(groupSize);
                int bestCost = 100000000;

                std::function<void(size_t, int)> search = [&](size_t noteOffset, int cost)
                {
                    if (cost >= bestCost)
                        return;
                    if (noteOffset == groupSize)
                    {
                        const int rootFret = current[0].fret;
                        int total = cost;
                        for (size_t j = 0; j < groupSize; ++j)
                        {
                            // Prefer a contiguous bass-to-treble shape beginning on string 6.
                            total += std::abs(current[j].stringIndex - static_cast<int>(j)) * 80;
                            total += std::max(0, current[j].fret - rootFret - 4) * 25;
                        }
                        if (previousRootFret >= 0.0)
                            total += static_cast<int>(std::abs(rootFret - previousRootFret) * 12.0);
                        if (total < bestCost)
                        {
                            bestCost = total;
                            best = current;
                        }
                        return;
                    }

                    const auto& note = outputNotes[order[noteOffset]];
                    const int lastString = noteOffset == 0 ? -1 : current[noteOffset - 1].stringIndex;
                    for (int stringIndex = lastString + 1; stringIndex < 4; ++stringIndex)
                    {
                        // Slots beyond the tuning (or marked empty) never
                        // receive a chord tone.
                        if (chordOpenStrings[static_cast<size_t>(stringIndex)]
                            == GuitarTuning::emptyNote)
                            continue;

                        const int fret = note.midiNote - chordOpenStrings[static_cast<size_t>(stringIndex)];
                        if (fret < 0 || fret > GuitarTuning::fretLimit(tuning))
                            continue;
                        // The index-finger barre/root is the lowest fretted point of this shape.
                        if (noteOffset > 0 && fret < current[0].fret)
                            continue;
                        current[noteOffset] = { stringIndex, fret };
                        const int localCost = std::abs(stringIndex - static_cast<int>(noteOffset)) * 80
                                            + (fret == 0 ? 3 : 0);
                        search(noteOffset + 1, cost + localCost);
                    }
                };
                search(0, 0);

                if (bestCost < 100000000)
                {
                    const int rootFret = best[0].fret;
                    std::vector<int> fingers(groupSize, 1);
                    for (size_t j = 0; j < groupSize; ++j)
                    {
                        if (best[j].fret == rootFret)
                        {
                            // Only the index finger may barre, and no chord note sits below it.
                            fingers[j] = 1;
                            continue;
                        }

                        int sameFretRank = 0;
                        for (size_t k = 0; k < j; ++k)
                            if (best[k].fret == best[j].fret && best[k].fret > rootFret)
                                ++sameFretRank;

                        if (sameFretRank > 0)
                            fingers[j] = std::min(4, 3 + sameFretRank); // separate ring/pinky fingers, not a barre
                        else
                            fingers[j] = juce::jlimit(2, 4, best[j].fret - rootFret + 1);
                    }

                    for (size_t j = 0; j < groupSize; ++j)
                    {
                        auto& note = outputNotes[order[j]];
                        note.stringIndex = best[j].stringIndex;
                        note.fret = best[j].fret;
                        note.finger = fingers[j];
                    }
                    previousRootFret = static_cast<double>(rootFret);
                }
            }
            groupBegin = groupEnd;
        }
    }

    DBG("Total guitar notes: "
        + juce::String(
            static_cast<int>(outputNotes.size())));

    for (size_t i = 0;
        i < outputNotes.size() && i < 30;
        ++i)
    {
        const auto& note = outputNotes[i];

        DBG(
            "Note "
            + juce::String(static_cast<int>(i))
            + ": beat="
            + juce::String(note.startBeat, 3)
            + " midi="
            + juce::String(note.midiNote)
            + " string="
            + juce::String(note.stringIndex + 1)
            + " fret="
            + juce::String(note.fret)
            + " duration="
            + juce::String(note.durationBeats, 3));
    }

    return !outputNotes.empty();
}

void MidiParser::processTrack(
    const juce::MidiMessageSequence& sequence,
    double ticksPerQuarterNote,
    std::vector<TabNote>& outputNotes)
{
    struct ActiveNote
    {
        int midiNote = 0;
        double startBeat = 0.0;
        int channel = 1;
        // Velocity is kept only to recognise the dead-note marker: velocity 1
        // is reserved for a muted attack, every real note is >= 2.
        int velocity = 0;
        // Pitch-wheel position (in semitones) when the note started, and the
        // highest position seen while it sounded. A Guitar Pro bend arrives as
        // a ramp of pitch-wheel events, so the peak names the bend target.
        double startBend = 0.0;
        double peakBend = 0.0;
        double peakBendBeat = 0.0;
    };

    std::vector<ActiveNote> activeNotes;

    // Per-channel pitch-wheel state. 2 semitones is the General MIDI default;
    // a file may widen it with RPN 0,0 (pitch-bend sensitivity).
    std::array<double, 16> channelBend{};
    std::array<double, 16> bendRange{};
    bendRange.fill(2.0);

    int rpnMsb = -1;
    int rpnLsb = -1;

    const int numEvents =
        sequence.getNumEvents();

    for (int i = 0;
        i < numEvents;
        ++i)
    {
        const auto* event =
            sequence.getEventPointer(i);

        if (event == nullptr)
            continue;

        const auto& message =
            event->message;

        const double time =
            message.getTimeStamp();

        const int channel = juce::jlimit(1, 16, message.getChannel());
        const auto channelIndex = static_cast<size_t>(channel - 1);

        // A pitch wheel moves every sounding note of the channel: the chart
        // bends the string, not one event.
        if (message.isPitchWheel())
        {
            const double normalized =
                (static_cast<double>(message.getPitchWheelValue()) - 8192.0) / 8192.0;
            const double breakingRange = bendRange[channelIndex];
            channelBend[channelIndex] = normalized * breakingRange;

            for (auto& active : activeNotes)
            {
                if (active.channel != channel)
                    continue;

                if (std::abs(channelBend[channelIndex]) > std::abs(active.peakBend))
                {
                    active.peakBend = channelBend[channelIndex];
                    active.peakBendBeat = time / ticksPerQuarterNote;
                }
            }

            continue;
        }

        // RPN 0,0 sets the bend sensitivity; some editors write 12 or 24
        // semitones for whammy-heavy tracks.
        if (message.isController())
        {
            const int controller = message.getControllerNumber();
            const int value = message.getControllerValue();

            if (controller == 101) rpnMsb = value;
            else if (controller == 100) rpnLsb = value;
            else if (controller == 6 && rpnMsb == 0 && rpnLsb == 0)
                bendRange[channelIndex] = juce::jlimit(1.0, 24.0, static_cast<double>(value));

            continue;
        }

        if (message.isNoteOn() &&
            message.getVelocity() > 0)
        {
            ActiveNote active;

            active.midiNote =
                message.getNoteNumber();

            active.startBeat =
                time / ticksPerQuarterNote;

            active.channel = channel;
            active.velocity = message.getVelocity();
            active.startBend = channelBend[channelIndex];
            active.peakBend = active.startBend;
            active.peakBendBeat = active.startBeat;

            activeNotes.push_back(active);
        }
        else if (message.isNoteOff())
        {
            const int midiNote =
                message.getNoteNumber();

            for (int j =
                static_cast<int>(activeNotes.size()) - 1;
                j >= 0;
                --j)
            {
                if (activeNotes[j].midiNote == midiNote
                    && activeNotes[j].channel == channel)
                {
                    const auto active =
                        activeNotes[j];

                    const double durationTicks =
                        juce::jmax(
                            0.0,
                            time -
                            (active.startBeat * ticksPerQuarterNote));

                    const double durationBeats =
                        durationTicks /
                        ticksPerQuarterNote;

                    // Keep the written pitch: the chart-wide octave is chosen
                    // once all tracks are collected, so a melody keeps its
                    // up/down contour instead of being shifted note by note.
                    TabNote note;

                    note.midiNote = midiNote;
                    note.startBeat = active.startBeat;
                    note.durationBeats = durationBeats;

                    // Velocity 1 is the reserved dead-note marker written by
                    // the server when a Guitar Pro note is muted. The pitch is
                    // kept for tab placement, but the note is not pitched.
                    note.isMuted = active.velocity <= 1;

                    // A pre-bent note (the wheel was already up at note-on) is
                    // written at its bent pitch; a normal bend climbs from the
                    // written note to the peak. A muted note cannot bend.
                    if (! note.isMuted)
                    {
                        if (active.startBend >= 0.5)
                        {
                            note.bendSemitones = active.startBend;
                            note.bendReachBeats = 0.0;
                        }
                        else
                        {
                            const double peak = active.peakBend - active.startBend;

                            if (peak >= 0.5)
                            {
                                note.bendSemitones = peak;
                                note.bendReachBeats = juce::jmax(
                                    0.0, active.peakBendBeat - active.startBeat);
                            }
                        }
                    }

                    outputNotes.push_back(note);

                    activeNotes.erase(
                        activeNotes.begin() + j);


                    break;
                }
            }
        }
    }
}
void MidiParser::fitChartToTuning(std::vector<TabNote>& notes,
                                  const GuitarTuning::Tuning& tuning,
                                  bool preservePositions)
{
    // A Guitar Pro chart carries its own strings and frets: keep them whenever
    // the player's instrument can sound the same pitch there. A MIDI chart has
    // no written position (every note is seeded on string 0), so the pitch
    // decides the string instead of putting the whole song on one string.
    fitChartToInstrument(notes, tuning, preservePositions);
}
