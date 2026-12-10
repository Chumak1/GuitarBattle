#pragma once

#include <JuceHeader.h>
#include <array>

#include "TabNote.h"
#include "TabMapper.h"

class TablatureComponent : public juce::Component,
    private juce::Timer
{
public:
    TablatureComponent();

    void setNotes(const std::vector<TabNote>& newNotes);

    /** Length of the chart in beats, including an outro with no notes (the
        audio/instrumental can run past the last note). 0 = the notes decide. */
    void setChartLength(double beats);

    /** Open strings of the selected tuning: a chart may be written for an
        instrument with more or fewer than six strings, and a slot may be
        marked as empty. The notes themselves come from the parser, which is
        re-run with the same tuning.
    */
    void setTuning(const GuitarTuning::Tuning& newTuning,
                   const juce::String& name);

    /** Original tuning of the loaded chart ("DROP D (D A D G B E) / CAPO 2").
        Drawn as a read-only hint in the header; empty for a MIDI-only song. */
    void setOriginalTuningHint(const juce::String& hint);

    void setPlayheadBeat(double beat);
    void setPlayheadRunning(bool shouldRun);
    void setCountInDisplay(bool active, int count);

    /** Meter of the loaded song. The values are already normalised by the
        metronome; the tablature only needs them to place bar lines and to
        label the header. ``beatsPerMeasure`` is measured in quarter notes,
        so 7/8 gives 3.5.
    */
    void setTimeSignature(int numerator, int denominator);

    /** Guitar-Hero-style flash for a resolved hit. Callable from any thread:
        the actual UI work is posted to the message thread by MainComponent. */
    void flashNote(int noteIndex);

    void setBpm(double newBpm);

    void paint(juce::Graphics& g) override;

    void resized() override;

private:
    std::vector<TabNote> notes;

    // The card background, header and finger legend never change while the
    // playhead runs; drawing them into an image once per resize keeps the
    // 60 Hz repaint focused on the notes and the playhead.
    juce::Image staticLayer;
    bool staticLayerDirty = true;

    // Pre-rendered fret digits: laying out text for every visible note on every
    // frame was the dominant cost on dense, fast charts.
    std::array<juce::Image, 32> fretGlyphs;
    // Dead note glyph ("X", Guitar Pro style), cached for the same radius.
    juce::Image mutedGlyph;
    float fretGlyphRadius = 0.0f;

    // Adaptive repaint rate: 120 Hz halves the scroll step on fast charts when
    // a frame is cheap enough, 60 Hz keeps slow machines responsive.
    std::atomic<double> maxPaintMs { 0.0 };
    int timerHz = 60;
    int rateCheckTicks = 0;

    double playheadBeat = 0.0;
    bool playheadRunning = false;
    bool countInDisplayActive = false;
    int countInDisplayCount = 4;
    double bpm = 120.0;

    // End of the chart in beats; drives the progress bar.
    double totalBeats = 0.0;
    //: Declared chart length (outro included), or 0.
    double chartLengthBeats = 0.0;

    double syncedBeat = 0.0;
    juce::Time lastSyncTime;

    // Song meter. ``beatsPerMeasure`` is in quarter notes, so 4/4 = 4.0 and
    // 7/8 = 3.5. Bar lines, measure numbers and beat guides follow it.
    int timeSignatureNumerator = 4;
    int timeSignatureDenominator = 4;
    double beatsPerMeasure = 4.0;

    //: Same horizontal scale as the admin editor (BASE_PX_PER_BEAT), so the
    //: duration capsules look identical there and in play.
    double pixelsPerBeat = 88.0;
    float layoutStringSpacing = 26.0f;
    float layoutFirstStringY = 60.0f;

    static constexpr int maxStrings = GuitarTuning::maxStrings;

    //: Number of string lines, including the slots marked as empty.
    int stringCount = 6;

    GuitarTuning::Tuning tuning = GuitarTuning::standardTuning();
    juce::String tuningName = "STANDARD";
    //: Original chart tuning, read-only. Kept in the static header layer.
    juce::String originalTuningHint;

    static juce::Colour getFingerColour(int finger);
    juce::String getStringName(int stringIndex) const;
    bool isStringActive(int stringIndex) const;
    void recomputeTotalBeats();

    void drawString(
        juce::Graphics& g,
        int stringIndex,
        float y);

    void drawNote(
        juce::Graphics& g,
        const TabNote& note,
        float x,
        float y,
        float noteRadius,
        int noteIndex,
        double nowMs,
        double targetStartBeat);

    /** Slide glyph (docs/TAB_NOTATION.md): a diagonal line to the destination
        note head, or the short variant when the slide has no destination. */
    void drawSlide(
        juce::Graphics& g,
        const TabNote& note,
        float x,
        float y,
        float noteRadius,
        const TabNote* destination,
        float destinationX,
        float destinationY);

    void drawMeasureLines(
        juce::Graphics& g,
        float playheadX);

    void drawBeatGuides(
        juce::Graphics& g,
        float playheadX);

    void drawMeasureNumbers(
        juce::Graphics& g,
        float playheadX);

    void timerCallback() override;

    //: Recent hits, keyed by chart note index. UI thread only.
    struct HitFlash
    {
        int noteIndex = -1;
        double startMs = 0.0;
    };
    std::vector<HitFlash> hitFlashes;
    float flashIntensityFor(int noteIndex, double nowMs) const;

    JUCE_DECLARE_NON_COPYABLE_WITH_LEAK_DETECTOR(
        TablatureComponent)
};