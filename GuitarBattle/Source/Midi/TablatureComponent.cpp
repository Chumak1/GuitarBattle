#include "TablatureComponent.h"
#include "../UI/GameStyle.h"

#include <algorithm>

namespace
{
    constexpr float leftMargin = 62.0f;
    constexpr float rightMargin = 22.0f;

    constexpr float playheadPosition = 0.50f;

    juce::String formatClock(double seconds)
    {
        const int whole = juce::jmax(0, juce::roundToInt(seconds));
        const int minutes = whole / 60;
        const int secs = whole % 60;

        return juce::String(minutes) + ":"
            + (secs < 10 ? "0" : "") + juce::String(secs);
    }
}

//==============================================================================

TablatureComponent::TablatureComponent()
{
    // The tablature is drawn straight over the duel stage artwork, so the
    // component itself must stay transparent.
    setOpaque(false);
    startTimerHz(60);
}

//==============================================================================

void TablatureComponent::setNotes(const std::vector<TabNote>& newNotes)
{
    notes = newNotes;
    hitFlashes.clear();
    // Notes are addressed by start beat in paint(); sorting once keeps the
    // per-frame work proportional to the visible window instead of the whole
    // song, which matters for dense MIDI.
    std::stable_sort(notes.begin(), notes.end(),
                     [](const TabNote& a, const TabNote& b)
                     {
                         return a.startBeat < b.startBeat;
                     });

    recomputeTotalBeats();
}

void TablatureComponent::setChartLength(double beats)
{
    chartLengthBeats = juce::jmax(0.0, beats);
    recomputeTotalBeats();
}

void TablatureComponent::flashNote(int noteIndex)
{
    if (noteIndex < 0)
        return;

    const double now = juce::Time::getMillisecondCounterHiRes();

    // A record is kept for the whole written sustain, not only for the 320 ms
    // burst: paint() needs it to tell a held note from a released one. The
    // resolved result lingers briefly, then the record is pruned.
    // A resolved record is kept until its note has scrolled off the screen:
    // the pale gold result must survive the whole note, not a short timer.
    hitFlashes.erase(
        std::remove_if(hitFlashes.begin(), hitFlashes.end(),
                       [this, now](const HitFlash& flash)
                       {
                           if (flash.resolvedMs > 0.0)
                               return playheadBeat > flash.endBeat + 8.0
                                   && now - flash.resolvedMs > 400.0;

                           return now - flash.startMs > 12000.0;
                       }),
        hitFlashes.end());

    if (hitFlashes.size() >= 96)
        hitFlashes.erase(hitFlashes.begin());

    HitFlash flash;
    flash.noteIndex = noteIndex;
    flash.startMs = now;
    flash.lastGoodMs = now;

    if (noteIndex < static_cast<int>(notes.size()))
    {
        const auto& note = notes[static_cast<size_t>(noteIndex)];
        flash.startBeat = note.startBeat;
        flash.endBeat = note.startBeat
            + juce::jmax(0.0, note.durationBeats);
    }

    hitFlashes.push_back(flash);
    repaint();
}

void TablatureComponent::setLivePitch(int midiNote)
{
    const int clamped = (midiNote >= 0 && midiNote <= 127) ? midiNote : -1;

    if (clamped != liveMidiNote)
    {
        liveMidiNote = clamped;
        // The sustain indicator is the only thing that follows the pitch, so
        // a change only needs a repaint while a hit record is alive.
        if (! hitFlashes.empty())
            repaint();
    }
}

float TablatureComponent::flashIntensityFor(int noteIndex,
                                            double nowMs,
                                            double durationMs) const
{
    const double flashDurationMs = juce::jlimit(110.0, 320.0, durationMs);
    float intensity = 0.0f;

    for (const auto& flash : hitFlashes)
    {
        if (flash.noteIndex != noteIndex)
            continue;

        const double age = (nowMs - flash.startMs) / flashDurationMs;
        if (age >= 0.0 && age < 1.0)
            intensity = juce::jmax(intensity, static_cast<float>(1.0 - age));
    }

    return intensity;
}

void TablatureComponent::recomputeTotalBeats()
{
    totalBeats = 0.0;

    for (const auto& note : notes)
        totalBeats = juce::jmax(totalBeats,
                                note.startBeat + juce::jmax(0.0, note.durationBeats));

    if (totalBeats <= 0.0 && ! notes.empty())
        totalBeats = notes.back().startBeat + 1.0;

    // The declared chart length covers the outro an instrumental/preview can
    // play after the last note; the progress bar and bar count follow it.
    totalBeats = juce::jmax(totalBeats, chartLengthBeats);

    repaint();
}

//==============================================================================

void TablatureComponent::setTuning(const GuitarTuning::Tuning& newTuning,
                                   const juce::String& name)
{
    tuning = newTuning;
    tuning.count = juce::jlimit(1, maxStrings, tuning.count);
    stringCount = tuning.count;
    tuningName = name.isNotEmpty() ? name : juce::String("CUSTOM");
    staticLayerDirty = true;
    repaint();
}

void TablatureComponent::setOriginalTuningHint(const juce::String& hint)
{
    if (originalTuningHint == hint)
        return;

    originalTuningHint = hint;
    staticLayerDirty = true;
    repaint();
}

void TablatureComponent::resized()
{
    staticLayerDirty = true;
    repaint();
}

//==============================================================================

void TablatureComponent::setBpm(double newBpm)
{
    if (newBpm > 0.0)
        bpm = newBpm;
}

//==============================================================================

void TablatureComponent::setTimeSignature(int numerator, int denominator)
{
    timeSignatureNumerator = juce::jlimit(1, 32, numerator);
    timeSignatureDenominator = denominator > 0 ? denominator : 4;

    // Bars are measured in quarter notes because the playhead and the MIDI
    // note positions are: 4/4 = 4.0, 3/4 = 3.0, 7/8 = 3.5.
    beatsPerMeasure = static_cast<double>(timeSignatureNumerator)
        * 4.0
        / static_cast<double>(timeSignatureDenominator);

    staticLayerDirty = true;
    repaint();
}

//==============================================================================

void TablatureComponent::setPlayheadBeat(double beat)
{
    const auto now = juce::Time::getCurrentTime();

    // The audio engine reports the beat at the start of the audio block, which
    // is a little behind the wall-clock position the 60 Hz timer has already
    // extrapolated. Snapping back to it produced a visible one-frame stutter
    // on every 30 Hz sync, especially on dense tablature.
    if (playheadRunning
        && lastSyncTime.toMilliseconds() > 0
        && bpm > 0.0)
    {
        const double elapsedSeconds =
            static_cast<double>(now.toMilliseconds()
                                - lastSyncTime.toMilliseconds()) / 1000.0;
        const double extrapolated =
            syncedBeat + elapsedSeconds * bpm / 60.0;

        if (extrapolated > beat && extrapolated - beat < 0.5)
            beat = extrapolated;
    }

    syncedBeat = beat;
    playheadBeat = beat;
    lastSyncTime = now;

    // While the playhead is running the 60 Hz timer repaints continuously;
    // repainting here as well would double the paint rate for every 30 Hz
    // audio sync.
    if (! playheadRunning)
        repaint();
}

// Freeze the visual timeline during count-in and while the game is paused.
void TablatureComponent::setPlayheadRunning(bool shouldRun)
{
    playheadRunning = shouldRun;
    lastSyncTime = juce::Time::getCurrentTime();
    repaint();
}

void TablatureComponent::setCountInDisplay(bool active, int count)
{
    countInDisplayActive = active;
    countInDisplayCount = juce::jmax(1, count);
    repaint();
}

//==============================================================================

juce::Colour TablatureComponent::getFingerColour(int finger)
{
    // Tab note colours encode the recommended fretting-hand finger, not the string.
    switch (finger)
    {
    case 1: return UiColors::info;   // index
    case 2: return UiColors::green;  // middle
    // Orange, not the yellow-gold accent: the hit state is gold, so the ring
    // finger must not read as an already struck note.
    case 3: return juce::Colour (0xFFFF8A3C); // ring
    case 4: return UiColors::red;    // pinky
    default: return UiColors::muted; // open string
    }
}

//==============================================================================

juce::String TablatureComponent::getStringName(int stringIndex) const
{
    if (stringIndex < 0 || stringIndex >= stringCount)
        return "?";

    if (! isStringActive(stringIndex))
        return "-";

    return GuitarTuning::noteName(
        tuning.notes[static_cast<size_t>(stringIndex)], false);
}

//==============================================================================

bool TablatureComponent::isStringActive(int stringIndex) const
{
    return GuitarTuning::isActive(tuning, stringIndex);
}

//==============================================================================

void TablatureComponent::drawString(juce::Graphics& g, int stringIndex, float y)
{
    // Bass strings read slightly heavier than the treble strings.
    const float thickness = 1.3f + static_cast<float>(stringCount - 1 - stringIndex) * 0.34f;

    // A string the player marked as empty keeps its place in the diagram but
    // is drawn faintly: it exists on the instrument, yet no note may land on it.
    const float alpha = isStringActive(stringIndex)
        ? 0.62f + static_cast<float>(stringCount - 1 - stringIndex) * 0.05f
        : 0.18f;

    g.setColour(UiColors::text.withAlpha(juce::jmin(1.0f, alpha)));
    g.fillRect(leftMargin, y - thickness * 0.5f,
               static_cast<float>(getWidth()) - leftMargin - rightMargin,
               thickness);
}

//==============================================================================

void TablatureComponent::drawMeasureLines(juce::Graphics& g, float playheadX)
{
    if (pixelsPerBeat <= 0.0)
        return;

    const double firstMeasure = std::floor(playheadBeat / beatsPerMeasure) - 2.0;
    const int firstMeasureIndex = static_cast<int>(firstMeasure);
    const float top = layoutFirstStringY - 14.0f;
    const float bottom = layoutFirstStringY + layoutStringSpacing * static_cast<float>(juce::jmax(1, stringCount - 1)) + 14.0f;

    for (int measure = firstMeasureIndex; measure < firstMeasureIndex + 8; ++measure)
    {
        const double measureBeat = static_cast<double>(measure) * beatsPerMeasure;
        const double relativeBeat = measureBeat - playheadBeat;
        const float x = playheadX + static_cast<float>(relativeBeat * pixelsPerBeat);

        if (x < leftMargin || x > getWidth() - rightMargin)
            continue;

        g.setColour(UiColors::borderStrong.withAlpha(0.70f));
        g.fillRect(x, top, 1.0f, bottom - top);
    }
}

//==============================================================================

void TablatureComponent::drawBeatGuides(juce::Graphics& g, float playheadX)
{
    if (pixelsPerBeat <= 0.0)
        return;

    // Guides follow the meter's beat unit: a 7/8 bar shows seven eighth-note
    // guides instead of four quarter-note ones. Bar lines are drawn by
    // drawMeasureLines(), so the first click of every bar is skipped here.
    const int beatsPerBar = juce::jmax(1, timeSignatureNumerator);

    const double clickStep =
        beatsPerMeasure / static_cast<double>(beatsPerBar);

    if (clickStep <= 0.0)
        return;

    const int firstIndex =
        static_cast<int>(std::floor(playheadBeat / clickStep)) - 8;

    const float top = layoutFirstStringY - 5.0f;
    const float bottom = layoutFirstStringY + layoutStringSpacing * static_cast<float>(juce::jmax(1, stringCount - 1)) + 7.0f;

    for (int index = firstIndex; index < firstIndex + 16; ++index)
    {
        if (index % beatsPerBar == 0)
            continue;

        const double beatPosition = static_cast<double>(index) * clickStep;
        const double relativeBeat = beatPosition - playheadBeat;
        const float x = playheadX + static_cast<float>(relativeBeat * pixelsPerBeat);

        if (x < leftMargin || x > getWidth() - rightMargin)
            continue;

        g.setColour(UiColors::border.withAlpha(0.44f));
        g.fillRect(x, top, 1.0f, bottom - top);
    }
}

//==============================================================================

void TablatureComponent::drawMeasureNumbers(juce::Graphics& g, float playheadX)
{
    if (pixelsPerBeat <= 0.0)
        return;

    const double firstMeasure = std::floor(playheadBeat / beatsPerMeasure) - 2.0;
    const int firstMeasureIndex = static_cast<int>(firstMeasure);

    g.setFont(GameUi::eyebrow(8.5f));

    // Keep the measure numbers attached to the staff instead of a fixed
    // header offset; the staff is vertically centred in the larger card.
    const int measureNumberY = static_cast<int>(layoutFirstStringY) - 21;

    for (int measure = firstMeasureIndex; measure < firstMeasureIndex + 8; ++measure)
    {
        const double measureBeat = static_cast<double>(measure) * beatsPerMeasure;
        const double relativeBeat = measureBeat - playheadBeat;
        const float x = playheadX + static_cast<float>(relativeBeat * pixelsPerBeat);

        if (x < leftMargin || x > getWidth() - rightMargin)
            continue;

        g.setColour(UiColors::muted.withAlpha(0.78f));
        g.drawText(juce::String(measure + 1),
                   static_cast<int>(x + 5.0f), measureNumberY, 38, 14,
                   juce::Justification::left, false);
    }
}

//==============================================================================

void TablatureComponent::drawNote(juce::Graphics& g,
                                  const TabNote& note,
                                  float x,
                                  float y,
                                  float noteRadius,
                                  int noteIndex,
                                  double nowMs,
                                  double targetStartBeat,
                                  double capsuleEndBeat)
{
    // Every dead note is gray: the circle, its ring and the X itself use the
    // same neutral tone, so an X never reads as a coloured, scorable note.
    const auto colour = note.isMuted ? UiColors::muted
                                     : getFingerColour(note.finger);

    const double distance = note.startBeat - playheadBeat;

    // A note is past once its written duration is over. The previous narrow
    // +/- 0.20 beat test dimmed the head while the player was still holding it.
    const bool isPast = distance <= -juce::jmax(0.20, note.durationBeats);

    // Duration capsule exactly like the admin editor: the head spans the
    // written length, so an eighth, a quarter and a half note are visibly
    // different instead of three identical circles. The fret digit stays at
    // the start of the capsule, where the next notes cannot cover it.
    // A tie continues the note instead of adding another head: the capsule
    // runs to the end of the tie chain (capsuleEndBeat), so the tablature
    // reads as one sustained note, exactly like Guitar Pro's continuation.
    const double capsuleBeats = juce::jmax(note.durationBeats,
                                           capsuleEndBeat - note.startBeat);
    const float capsuleWidth = juce::jmax(
        noteRadius * 2.0f,
        static_cast<float>(juce::jmax(0.0, capsuleBeats) * pixelsPerBeat));

    const juce::Rectangle<float> body(x - noteRadius, y - noteRadius,
                                      capsuleWidth, noteRadius * 2.0f);

    // Gold response on the hit, then pale gold for the rest of the note's life
    // on screen. The record for this note says whether the player is holding
    // the pitch or dropped it, so the same gold can show a finished hold and
    // an unfinished one. The burst is scaled to the note: a 16th must not keep
    // glowing long after it has been played.
    const double noteMs = bpm > 0.0
        ? note.durationBeats * 60000.0 / bpm
        : 320.0;
    const float flash = flashIntensityFor(noteIndex, nowMs, noteMs);

    const HitFlash* flashRecord = nullptr;

    for (const auto& record : hitFlashes)
    {
        if (record.noteIndex == noteIndex)
        {
            flashRecord = &record;
            break;
        }
    }

    const bool wasHit = flashRecord != nullptr && ! note.isMuted;

    const bool judgeSustain = wasHit
        && flashRecord->endBeat - flashRecord->startBeat >= 0.30
        && ! note.isSlide() && ! note.hasBend();

    const bool holding = judgeSustain
        && ! flashRecord->broken
        && playheadBeat > flashRecord->startBeat
        && playheadBeat < flashRecord->endBeat;

    const bool holdBroken = judgeSustain && flashRecord->broken;
    const bool attackBurst = flash > 0.001f;

    // The gold ring marks only the single current/next note, at its own time.
    // The previous distance window caught several upcoming notes at once, so
    // most of the chart looked highlighted before the playhead reached it.
    const bool isTarget = ! note.isMuted
        && targetStartBeat >= 0.0
        && std::abs(note.startBeat - targetStartBeat) < 1.0e-4;

    // Note heads use the same 3D language as the gold buttons: a darker base
    // lip under the head, a vertical gradient body and a glossy cap. The digit
    // is drawn on top of it and stays black.
    const float lipHeight = juce::jlimit(2.0f, 4.5f, noteRadius * 0.34f);
    const auto headBody = body.withTrimmedBottom(lipHeight);

    juce::Path headPath;
    headPath.addRoundedRectangle(headBody, noteRadius);

    auto base = note.isMuted ? UiColors::surface2
                             : (isPast ? colour.withMultipliedSaturation(0.45f)
                                       : colour);
    const auto paleGold = UiColors::accent.interpolatedWith(
        juce::Colours::white, 0.55f);

    if (wasHit && ! note.isMuted)
        base = attackBurst ? UiColors::accentStrong : paleGold;

    const auto lipColour = base.darker(0.60f);

    // Gold glow: strong on the hit, softer while the note is being held, and
    // only the brand ring before it. Everything stays in the gold family.
    if (isTarget || attackBurst || holding)
    {
        const auto glowColour = attackBurst ? UiColors::accentStrong
                                            : UiColors::accent;
        const float glowAlpha = attackBurst ? 0.95f * flash
            : (holding ? 0.60f : 0.45f);
        const int glowRadius = juce::roundToInt(attackBurst ? 20.0f : 12.0f);

        juce::DropShadow glow(glowColour.withAlpha(glowAlpha),
                              glowRadius, { 0, 0 });
        glow.drawForPath(g, headPath);
    }

    // Depth: the lip stays visible at the bottom of the head.
    g.setColour(lipColour);
    g.fillRoundedRectangle(body, noteRadius);

    juce::ColourGradient gradient(
        note.isMuted ? base.brighter(0.16f) : base.brighter(0.18f),
        headBody.getX(), headBody.getY(),
        note.isMuted ? base : base.darker(0.10f),
        headBody.getX(), headBody.getBottom(), false);
    g.setGradientFill(gradient);
    g.fillRoundedRectangle(headBody, noteRadius);

    // Glossy cap, top highlight and the hit animation. The sweep runs while
    // the note is struck or held, in gold, like the Guitar Hero pads.
    {
        juce::Graphics::ScopedSaveState save(g);
        g.reduceClipRegion(headPath);

        juce::ColourGradient gloss(
            juce::Colours::white.withAlpha(note.isMuted ? 0.10f
                                                        : (wasHit ? 0.45f : 0.34f)),
            headBody.getX(), headBody.getY(),
            juce::Colours::white.withAlpha(0.0f),
            headBody.getX(), headBody.getCentreY(), false);
        g.setGradientFill(gloss);
        g.fillRect(headBody.withHeight(headBody.getHeight() * 0.55f));

        if (! note.isMuted)
        {
            g.setColour(juce::Colours::white.withAlpha(wasHit ? 0.60f : 0.45f));
            g.fillRoundedRectangle(headBody.reduced(2.5f).withHeight(1.2f),
                                   0.6f);
        }

        if (wasHit && (attackBurst || holding))
        {
            const double nowMs = juce::Time::getMillisecondCounterHiRes();
            constexpr double sweepMs = 1300.0;
            const float phase = static_cast<float>(
                std::fmod(nowMs, sweepMs) / sweepMs);
            const float bandX = headBody.getX() - 30.0f
                                + (headBody.getWidth() + 60.0f) * phase;
            const float skew = headBody.getHeight() * 0.9f;
            const float bandWidth = juce::jmax(8.0f,
                                               headBody.getHeight() * 0.5f);

            juce::Path band;
            band.startNewSubPath(bandX, headBody.getBottom());
            band.lineTo(bandX + skew, headBody.getY());
            band.lineTo(bandX + skew + bandWidth, headBody.getY());
            band.lineTo(bandX + bandWidth, headBody.getBottom());
            band.closeSubPath();

            g.setColour(juce::Colours::white.withAlpha(attackBurst ? 0.42f
                                                                   : 0.24f));
            g.fillPath(band);
        }
    }

    // An unfinished hold keeps the gold: the held part stays pale gold and the
    // part that was not played is a deeper gold, with a gold tick at the
    // release point. No red, no white: the note stays gold until it leaves the
    // screen.
    if (holdBroken)
    {
        const double breakBeat = flashRecord->brokenBeat;
        const float breakX = x - noteRadius + juce::jlimit(
            0.0f, capsuleWidth,
            static_cast<float>((breakBeat - note.startBeat) * pixelsPerBeat));

        g.saveState();
        g.reduceClipRegion(headPath);

        if (breakX < headBody.getRight() - 1.0f)
        {
            g.setColour(UiColors::accentStrong.withAlpha(0.55f));
            g.fillRect(breakX, headBody.getY(),
                       headBody.getRight() - breakX, headBody.getHeight());
        }

        if (breakX > headBody.getX() + 1.0f && breakX < headBody.getRight() - 1.0f)
        {
            g.setColour(UiColors::accentStrong);
            g.fillRect(breakX, headBody.getY() + 1.0f,
                       1.5f, headBody.getHeight() - 2.0f);
        }

        g.restoreState();
    }

    // A hit note keeps a gold outline for the rest of its life on screen; a
    // plain note uses the editor's 1 px light outline.
    g.setColour(note.isMuted ? UiColors::muted.withAlpha(0.9f)
                             : (wasHit ? UiColors::accentStrong
                                       : juce::Colours::white.withAlpha(
                                             0.42f + 0.50f * flash)));
    g.drawRoundedRectangle(headBody, noteRadius, 1.0f);

    // Seam between the body and the lip.
    g.setColour(juce::Colours::black.withAlpha(0.35f));
    g.drawLine(headBody.getX() + 2.5f, headBody.getBottom() + 0.5f,
               headBody.getRight() - 2.5f, headBody.getBottom() + 0.5f, 1.0f);

    if (isTarget)
    {
        // Until the note is hit the ring is gold; the hit fills it with gold.
        g.setColour(UiColors::accent);
        g.drawRoundedRectangle(body.expanded(3.0f), noteRadius + 3.0f, 2.5f);
    }

    // Bend/slide reach: a tick where the ramp arrives, so a long bend reads as
    // "ramp then hold" on the duration capsule.
    if ((note.hasBend() || note.isSlide()) && note.bendReachBeats > 0.01
        && ! note.isMuted)
    {
        const float tickX = x + static_cast<float>(note.bendReachBeats * pixelsPerBeat);
        const float tailEnd = x - noteRadius + capsuleWidth;

        if (tickX > body.getX() + 2.0f && tickX < tailEnd - 1.0f)
        {
            g.setColour(UiColors::accent.withAlpha(isPast ? 0.35f : 0.9f));
            g.fillRect(tickX, y - noteRadius * 0.8f, 1.5f, noteRadius * 1.6f);
        }
    }

    // The fret digit is cached as an outline once per radius: laying out text
    // for every visible note on every frame dominated the paint on dense, fast
    // charts, while an image cache made a small black digit look grey.
    if (fretGlyphRadius != noteRadius)
    {
        for (auto& path : fretGlyphs)
            path.clear();

        mutedGlyph.clear();
        fretGlyphRadius = noteRadius;
    }

    // A dead/muted note is drawn as "X" instead of a fret number, exactly like
    // Guitar Pro. It keeps the normal note circle, so the string/fret spacing
    // is unchanged.
    juce::Path& glyph = note.isMuted
        ? mutedGlyph
        : fretGlyphs[static_cast<size_t>(juce::jlimit(
              0,
              static_cast<int>(fretGlyphs.size()) - 1,
              note.fret))];

    // As in the editor: a 13 px digit centred on the note start, so the number
    // stays at the attack even when the duration capsule is long. Every fret
    // number is solid black on the light head, whether current, past, burning
    // white or dropped red; the dead-note X stays gray.
    if (glyph.isEmpty())
    {
        juce::GlyphArrangement arrangement;
        arrangement.addFittedText(
            GameUi::heading(juce::jmax(10.0f, noteRadius * 1.18f)),
            note.isMuted ? juce::String("X") : juce::String(note.fret),
            0.0f, 0.0f,
            noteRadius * 2.0f, noteRadius * 2.0f,
            juce::Justification::centred, 1);
        arrangement.createPath(glyph);
    }

    // The digit is centred in the body above the lip, not in the whole head.
    g.setColour(note.isMuted ? UiColors::muted : juce::Colours::black);
    g.fillPath(glyph,
               juce::AffineTransform::translation(x - noteRadius,
                                                  y - noteRadius
                                                      - lipHeight * 0.5f));

    // Vibrato as a wave inside the note body. It spans the whole duration
    // capsule, so a long vibrato is drawn long and an 8th keeps a short wave;
    // the fret digit stays at the attack and is never covered.
    if (note.hasEffect(effectVibrato) && ! note.isMuted)
    {
        const float left = body.getX() + 3.5f;
        const float right = body.getRight() - 3.5f;
        const float waveWidth = right - left;

        if (waveWidth > 3.0f)
        {
            const float amplitude = juce::jmax(1.2f, noteRadius * 0.15f);
            // Below the digit and above the base lip of the 3D head.
            const float waveY = y + noteRadius * 0.48f;
            const int periods = juce::jlimit(
                2, 12, juce::roundToInt(waveWidth / (noteRadius * 0.9f)));
            const int steps = periods * 8;

            juce::Path wave;
            wave.preallocateSpace(steps + 2);

            for (int step = 0; step <= steps; ++step)
            {
                const float t = static_cast<float>(step)
                    / static_cast<float>(steps);
                const float px = left + waveWidth * t;
                const float py = waveY
                    + std::sin(t * juce::MathConstants<float>::twoPi
                               * static_cast<float>(periods)) * amplitude;

                if (step == 0)
                    wave.startNewSubPath(px, py);
                else
                    wave.lineTo(px, py);
            }

            g.setColour(UiColors::background.withAlpha(
                (holding || flash > 0.001f) ? 0.90f : 0.78f));
            g.strokePath(wave, juce::PathStrokeType(
                1.3f, juce::PathStrokeType::curved,
                juce::PathStrokeType::rounded));
        }
    }

    // Effects exactly as the admin editor draws them: one row per Guitar Pro
    // position, several labels in a row side by side and centred on the note,
    // gold with a dark halo so a label stays readable over the string lines.
    {
        juce::StringArray rows[3];

        const auto add = [&rows] (int row, const char* text)
        {
            rows[row].add(text);
        };

        // Vibrato is not a text badge: it is drawn as a wave inside the note
        // body, stretched over the written duration, so the player sees how
        // long the vibrato has to be held.
        if (note.hasEffect(effectAccent))             add(0, ">");
        if (note.hasEffect(effectHeavyAccent))        add(0, ">>");
        if (note.hasEffect(effectTapping))            add(0, "T");

        if (note.hasEffect(effectTrill))              add(1, "tr~~");
        if (note.hasEffect(effectTremolo))            add(1, "///");
        if (note.hasEffect(effectHarmonicArtificial)) add(1, "H<>");
        if (note.hasEffect(effectHarmonicPinch))      add(1, "P.H.");

        if (note.hasEffect(effectPalmMute))           add(2, "P.M.");
        if (note.hasEffect(effectLetRing))            add(2, "let ring");
        if (note.hasEffect(effectGrace))              add(2, "gr");

        g.setFont(GameUi::heading(9.5f));

        for (int row = 0; row < 3; ++row)
        {
            const auto& labels = rows[row];

            if (labels.isEmpty())
                continue;

            constexpr float gap = 7.0f;
            juce::Array<float> widths;
            float total = 0.0f;

            for (const auto& label : labels)
            {
                // The editor reserves 5 px per character.
                const float width = juce::jmax(
                    9.0f, static_cast<float>(label.length()) * 5.0f);
                widths.add(width);
                total += width;
            }

            total += gap * static_cast<float>(labels.size() - 1);

            const float rowCentreY = y
                - noteRadius * (2.35f + static_cast<float>(row));
            float cursor = x - total * 0.5f;

            for (int index = 0; index < labels.size(); ++index)
            {
                const float centreX = cursor + widths[index] * 0.5f;
                const float boxWidth = juce::jmax(60.0f, widths[index] + 14.0f);
                const juce::Rectangle<float> box(centreX - boxWidth * 0.5f,
                                                 rowCentreY - 7.0f,
                                                 boxWidth, 14.0f);

                // Dark halo first (the editor's paint-order: stroke), then the
                // gold label on top.
                g.setColour(juce::Colours::black.withAlpha(0.72f));

                for (const auto offset : { juce::Point<float>(-1.0f, 0.0f),
                                           juce::Point<float>(1.0f, 0.0f),
                                           juce::Point<float>(0.0f, -1.0f),
                                           juce::Point<float>(0.0f, 1.0f) })
                {
                    g.drawText(labels[index],
                               box.translated(offset.x, offset.y),
                               juce::Justification::centred, false);
                }

                g.setColour(isPast ? UiColors::muted.withAlpha(0.50f)
                                   : UiColors::accent);
                g.drawText(labels[index], box,
                           juce::Justification::centred, false);

                cursor += widths[index] + gap;
            }
        }

        // Staccato: a dot under the note head.
        if (note.hasEffect(effectStaccato))
        {
            g.setColour(juce::Colours::black.withAlpha(0.85f));
            g.fillEllipse(x - 2.9f, y + noteRadius + 3.9f, 5.8f, 5.8f);
            g.setColour(UiColors::accent);
            g.fillEllipse(x - 2.1f, y + noteRadius + 4.7f, 4.2f, 4.2f);
        }

        // Ghost: parentheses around the fret digit.
        if (note.hasEffect(effectGhost) && ! note.isMuted)
        {
            g.setColour(UiColors::accent);
            g.setFont(GameUi::heading(13.0f));
            g.drawText("(",
                       juce::Rectangle<float>(x - 14.0f, y - 7.0f, 8.0f, 14.0f),
                       juce::Justification::centred, false);
            g.drawText(")",
                       juce::Rectangle<float>(x + 6.0f, y - 7.0f, 8.0f, 14.0f),
                       juce::Justification::centred, false);
        }

        // Natural harmonic: the diamond head from the editor.
        if (note.hasEffect(effectHarmonicNatural))
        {
            const float r = noteRadius * 0.95f;
            juce::Path diamond;
            diamond.startNewSubPath(x, y - r);
            diamond.lineTo(x + r, y);
            diamond.lineTo(x, y + r);
            diamond.lineTo(x - r, y);
            diamond.closeSubPath();

            g.setColour(UiColors::accent);
            g.strokePath(diamond, juce::PathStrokeType(1.3f));
        }

        // Grace: a small grace note before the main head.
        if (note.hasEffect(effectGrace))
        {
            const float gx = x - noteRadius * 1.9f;

            g.setColour(UiColors::surface2);
            g.fillEllipse(gx - 3.2f, y - 5.2f, 6.4f, 6.4f);
            g.setColour(UiColors::accent);
            g.drawEllipse(gx - 3.2f, y - 5.2f, 6.4f, 6.4f, 1.0f);
            g.drawLine(gx + 2.6f, y - 3.0f, gx + 2.6f, y - 13.0f, 1.0f);
        }
    }

    // H / P above the target note only (docs/TAB_NOTATION.md): about 0.65x the
    // fret digit height, baseline 1.15x the note radius above the string line.
    if (note.isLegato() && ! note.isMuted)
    {
        const juce::String letter =
            note.technique == TabTechnique::hammerOn ? "H" : "P";
        const float letterHeight = juce::jmax(7.5f, noteRadius * 0.88f);
        const float centreY = y - noteRadius * 1.15f - letterHeight * 0.5f;

        g.setColour(isPast ? colour.withAlpha(0.35f) : UiColors::accent);
        g.setFont(GameUi::heading(letterHeight));
        g.drawText(letter,
                   juce::Rectangle<float>(x - noteRadius,
                                          centreY - letterHeight * 0.65f,
                                          noteRadius * 2.0f,
                                          letterHeight * 1.3f),
                   juce::Justification::centred, false);
    }

    // A bend is a curve, not an arrow: up from the head to the peak over
    // bendReachBeats, then — when the chart releases it — a second curve back
    // down over bendReleaseBeats. Each arc prints its interval in Guitar Pro
    // notation (quarter tones: 1/4, 1/2, 3/4, 1, 1 1/2, ...).
    if (note.hasBend() && ! note.isMuted && ! note.isSlide())
    {
        const auto bendName = [] (double semitones) -> juce::String
        {
            const int quarterTones = juce::jmax(
                1, juce::roundToInt(std::abs(semitones) * 2.0));
            const int wholeSteps = quarterTones / 4;
            const int fraction = quarterTones % 4;

            if (fraction == 0)
                return juce::String(wholeSteps);

            const char* suffix = fraction == 1 ? "1/4"
                               : fraction == 2 ? "1/2"
                                               : "3/4";

            return wholeSteps > 0
                ? juce::String(wholeSteps) + " " + suffix
                : juce::String(suffix);
        };

        const auto bendColour = isPast ? colour.withAlpha(0.40f)
                                       : UiColors::accent;
        const float baseY = y - noteRadius - 2.5f;
        const float peakHeight = juce::jlimit(
            6.0f, 26.0f,
            5.0f + static_cast<float>(std::abs(note.bendSemitones)) * 3.2f);
        const float reachX = x + juce::jmax(
            6.0f, static_cast<float>(note.bendReachBeats * pixelsPerBeat));
        const float peakY = baseY - peakHeight;

        g.setColour(bendColour);

        juce::Path up;
        up.startNewSubPath(x, baseY);
        up.quadraticTo((x + reachX) * 0.5f, baseY - peakHeight * 1.15f,
                       reachX, peakY);
        g.strokePath(up, juce::PathStrokeType(1.6f,
                                              juce::PathStrokeType::curved,
                                              juce::PathStrokeType::rounded));

        {
            juce::Path arrow;
            arrow.addTriangle(reachX - 3.0f, peakY + 4.0f,
                              reachX + 3.0f, peakY + 4.0f,
                              reachX, peakY - 1.0f);
            g.fillPath(arrow);
        }

        g.setFont(GameUi::heading(juce::jmax(9.0f, noteRadius * 0.85f)));
        g.drawText(bendName(note.bendSemitones),
                   juce::Rectangle<float>(reachX + 5.0f, peakY - 5.0f,
                                          40.0f, 12.0f),
                   juce::Justification::centredLeft, false);

        if (note.hasBendRelease())
        {
            const float releaseX = reachX + juce::jmax(
                8.0f,
                static_cast<float>((note.bendReleaseBeats
                                    - note.bendReachBeats) * pixelsPerBeat));
            const float dropRatio = juce::jlimit(
                0.15f, 1.0f,
                static_cast<float>(note.bendReleaseSemitones
                                   / juce::jmax(0.01, note.bendSemitones)));
            const float endY = peakY + peakHeight * dropRatio;

            juce::Path down;
            down.startNewSubPath(reachX, peakY);
            down.quadraticTo((reachX + releaseX) * 0.5f,
                             peakY + peakHeight * dropRatio * 0.9f,
                             releaseX, endY);
            g.strokePath(down, juce::PathStrokeType(1.6f,
                                                    juce::PathStrokeType::curved,
                                                    juce::PathStrokeType::rounded));

            {
                juce::Path arrow;
                arrow.addTriangle(releaseX - 3.0f, endY - 4.0f,
                                  releaseX + 3.0f, endY - 4.0f,
                                  releaseX, endY + 1.0f);
                g.fillPath(arrow);
            }

            g.drawText(bendName(note.bendReleaseSemitones),
                       juce::Rectangle<float>(releaseX + 5.0f, endY - 5.0f,
                                              40.0f, 12.0f),
                       juce::Justification::centredLeft, false);
        }
    }
}

//==============================================================================

void TablatureComponent::drawSlide(
    juce::Graphics& g,
    const TabNote& note,
    float x,
    float y,
    float noteRadius,
    const TabNote* destination,
    float destinationX,
    float destinationY)
{
    if (! note.isSlide() || note.isMuted)
        return;

    const double distance = note.startBeat - playheadBeat;
    const bool isPast = distance <= -juce::jmax(0.20, note.durationBeats);
    const auto colour = isPast ? UiColors::accent.withAlpha(0.30f)
                               : UiColors::accent;
    // docs/TAB_NOTATION.md: max(1, noteRadius * 0.12), with a small gap so the
    // line never touches the note circle.
    const float thickness = juce::jmax(1.0f, noteRadius * 0.12f);
    const float gap = juce::jmax(2.0f, noteRadius * 0.24f);
    const bool up = note.slideUp;

    g.setColour(colour);

    if (destination != nullptr)
    {
        const float startX = x + noteRadius + gap;
        const float startY = y + (up ? noteRadius * 0.8f : -noteRadius * 0.8f);
        const float endX = destinationX - noteRadius - gap;
        const float endY = destinationY + (up ? -noteRadius * 0.8f
                                               : noteRadius * 0.8f);

        if (endX > startX + 2.0f)
        {
            g.drawLine(startX, startY, endX, endY, thickness);
            return;
        }
    }

    // Open-ended slide (or a destination hidden behind the next note): the
    // short slash attached to the note head.
    const float dx = noteRadius * 1.5f;
    g.drawLine(x + noteRadius + gap,
               y + (up ? noteRadius * 0.9f : -noteRadius * 0.9f),
               x + noteRadius + gap + dx,
               y + (up ? -noteRadius * 0.9f : noteRadius * 0.9f),
               thickness);
}

//==============================================================================

void TablatureComponent::paint(juce::Graphics& g)
{
    const auto paintStartMs = juce::Time::getMillisecondCounterHiRes();
    const double nowMs = paintStartMs;

    if (getWidth() <= 0 || getHeight() <= 0)
        return;

    const auto card = getLocalBounds().toFloat().reduced(1.0f);

    // The card background, header and finger legend are static: render them
    // into an image once per resize instead of on every 60 Hz frame.
    if (staticLayer.isNull()
        || staticLayer.getWidth() != getWidth()
        || staticLayer.getHeight() != getHeight()
        || staticLayerDirty)
    {
        staticLayer = juce::Image(juce::Image::ARGB, getWidth(), getHeight(), true);
        juce::Graphics sg(staticLayer);

        // The stage artwork stays visible under the tabs, but with a soft
        // vertical fade: at the low strings (bottom) the card is filled almost
        // solid, and toward the high strings (top) it opens up to the same
        // glass tint the controls use.
        {
            juce::ColourGradient fade(
                UiColors::surface.withAlpha(0.56f), card.getX(), card.getY(),
                UiColors::surface.withAlpha(0.98f), card.getX(), card.getBottom(),
                false);
            sg.setGradientFill(fade);
            sg.fillRoundedRectangle(card, 16.0f);
        }

        // Hairline border and the accent tick define the area.
        sg.setColour(UiColors::border.withAlpha(0.55f));
        sg.drawRoundedRectangle(card, 16.0f, 1.0f);

        sg.setColour(UiColors::accent);
        sg.fillRoundedRectangle(card.getX() + 22.0f, card.getY() + 1.0f,
                                56.0f, 2.0f, 1.0f);

        sg.reduceClipRegion(card.toNearestInt());

        // Header
        sg.setColour(UiColors::accent);
        sg.setFont(GameUi::eyebrow(10.0f));
        sg.drawText("TABLATURE",
                    juce::Rectangle<float>(24.0f, 12.0f, 150.0f, 18.0f),
                    juce::Justification::centredLeft, false);

        sg.setColour(UiColors::muted);
        sg.setFont(GameUi::font(10.5f));
        juce::String headerText = tuningName + " TUNING  /  "
            + GuitarTuning::label(tuning, false)
            + "  /  " + juce::String(timeSignatureNumerator)
            + "/" + juce::String(timeSignatureDenominator);

        // The chart keeps the tuning the song was written in; the game fits it
        // to the player's instrument. Both are shown so a Drop D song played in
        // standard tuning is never a surprise.
        if (originalTuningHint.isNotEmpty())
            headerText << "   /   ORIGINAL: " << originalTuningHint;

        sg.drawText(headerText,
                    juce::Rectangle<float>(180.0f, 12.0f,
                                           juce::jmax(220.0f,
                                                      static_cast<float>(getWidth()) - 520.0f),
                                           18.0f),
                    juce::Justification::centredLeft, false);

        const float legendX = static_cast<float>(getWidth()) - 212.0f;
        sg.setColour(UiColors::muted);
        sg.setFont(GameUi::eyebrow(7.5f));
        sg.drawText("FINGERING",
                    juce::Rectangle<float>(legendX - 118.0f, 13.0f, 110.0f, 14.0f),
                    juce::Justification::centredRight, false);

        for (int finger = 1; finger <= 4; ++finger)
        {
            const float cx = legendX + 8.0f + static_cast<float>(finger - 1) * 28.0f;
            const float cy = 20.0f;
            sg.setColour(getFingerColour(finger));
            sg.fillEllipse(cx - 8.0f, cy - 8.0f, 16.0f, 16.0f);
            sg.setColour(UiColors::background);
            sg.setFont(GameUi::font(9.0f, true));
            sg.drawText(juce::String(finger),
                        juce::Rectangle<int>(static_cast<int>(cx - 8.0f),
                                             static_cast<int>(cy - 8.0f), 16, 16),
                        juce::Justification::centred, false);
        }

        staticLayerDirty = false;
    }

    g.drawImageAt(staticLayer, 0, 0);
    g.reduceClipRegion(card.toNearestInt());

    //==========================================================================
    // Adaptive string layout

    // Use the full height of the enlarged tablature card: centre the staff
    // between the header and the footer beat pill, and let the strings
    // breathe much further apart than the old fixed 30 px ceiling. The
    // instrument may have more or fewer than six strings, so the spacing is
    // derived from the actual gap count.
    const float headerHeight = 56.0f;
    const float footerHeight = 38.0f;
    const float available = juce::jmax(0.0f, static_cast<float>(getHeight())
                                             - headerHeight - footerHeight);
    const int gapCount = juce::jmax(1, stringCount - 1);
    const float gapCountF = static_cast<float>(gapCount);

    // The admin editor's staff: strings 30 px apart, note radius 11, digit
    // 13 px. The game tablature uses the same sizes, so a chart looks the same
    // in the editor and in play; only a very short card compresses the gap.
    constexpr float editorStringGap = 30.0f;
    constexpr float editorNoteRadius = 11.0f;

    layoutStringSpacing = juce::jlimit(
        16.0f,
        editorStringGap,
        juce::jmin(editorStringGap, available / gapCountF));

    const float staffHeight = layoutStringSpacing * gapCountF;
    layoutFirstStringY = juce::jmax(58.0f,
                                    headerHeight + (available - staffHeight) * 0.5f);

    const float playheadX = static_cast<float>(getWidth()) * playheadPosition;

    drawBeatGuides(g, playheadX);
    drawMeasureLines(g, playheadX);
    drawMeasureNumbers(g, playheadX);

    for (int stringIndex = 0; stringIndex < stringCount; ++stringIndex)
    {
        const int displayRow = stringCount - 1 - stringIndex;
        const float y = layoutFirstStringY + displayRow * layoutStringSpacing;
        drawString(g, stringIndex, y);

        g.setColour(UiColors::text.withAlpha(isStringActive(stringIndex) ? 0.95f : 0.38f));
        g.setFont(GameUi::font(11.0f, true));
        g.drawText(getStringName(stringIndex),
                   juce::Rectangle<float>(8.0f, y - 9.0f, 30.0f, 18.0f),
                   juce::Justification::centred, false);
    }

    //==========================================================================
    // Notes

    // Only the notes inside the visible beat window are drawn. The vector is
    // sorted by start beat, so the scan starts at the first visible note and
    // stops as soon as notes leave the right edge. The fret font is created
    // once per paint instead of once per note.
    // Same note head as the editor (radius 11, 13 px digit); a compressed
    // staff scales it a little so the heads never touch.
    const float noteRadius = juce::jmin(
        editorNoteRadius, layoutStringSpacing * 0.40f);

    g.setFont(GameUi::heading(juce::jmax(8.0f, noteRadius * 1.18f)));

    // Exactly one current target: the note under the playhead, or the one
    // starting within a frame. Notes further ahead must not glow early.
    double targetStartBeat = -1.0;

    for (const auto& note : notes)
    {
        if (! note.isScoringNote())
            continue; // dead notes and tie heads are not targets

        if (note.startBeat + note.durationBeats <= playheadBeat - 0.02)
            continue;

        if (note.startBeat <= playheadBeat + 0.02)
        {
            targetStartBeat = note.startBeat;
            break;
        }

        if (note.startBeat > playheadBeat + 0.02)
            break;
    }

    if (pixelsPerBeat > 0.0 && ! notes.empty())
    {
        // Look back far enough to catch a long tied note whose head has already
        // scrolled past the left edge but whose capsule is still on screen.
        const double firstVisibleBeat =
            playheadBeat
            + (static_cast<double>(leftMargin) - static_cast<double>(playheadX))
                / pixelsPerBeat
            - 16.0;

        auto it = std::lower_bound(
            notes.begin(), notes.end(), firstVisibleBeat,
            [](const TabNote& note, double beat)
            {
                return note.startBeat < beat;
            });

        for (; it != notes.end(); ++it)
        {
            const double relativeBeat = it->startBeat - playheadBeat;
            const float x = playheadX
                + static_cast<float>(relativeBeat * pixelsPerBeat);

            if (x > static_cast<float>(getWidth()) + 40.0f)
                break;

            // A tie head is part of the previous note's capsule: it is not
            // drawn as a separate head and needs no arc.
            if (it->isTied)
                continue;

            // How far the tie chain of this note reaches. The chain continues
            // only through tied heads of the same string and pitch; the first
            // real attack on that string (or another pitch in the way) ends it,
            // otherwise the capsule would run across later notes and they would
            // appear to overlap.
            double capsuleEndBeat = it->startBeat
                + juce::jmax(0.0, it->durationBeats);

            for (auto next = it + 1; next != notes.end(); ++next)
            {
                if (next->startBeat > capsuleEndBeat + 16.0)
                    break;

                if (next->stringIndex != it->stringIndex)
                    continue;

                if (next->startBeat < capsuleEndBeat - 1.0e-3)
                    continue; // chord member or an earlier overlapping note

                if (! next->isTied || next->midiNote != it->midiNote)
                    break; // a new attack ends the chain

                capsuleEndBeat = next->startBeat
                    + juce::jmax(0.0, next->durationBeats);
            }

            // A long tied note is still visible after its head left the card:
            // cull by the capsule's right edge, not by the head's x.
            const float capsuleRight = x + static_cast<float>(
                (capsuleEndBeat - it->startBeat) * pixelsPerBeat);

            if (capsuleRight < leftMargin - 20.0f)
                continue;

            // A chart parsed for an older tuning can briefly hold a string
            // index that no longer exists; keep it inside the staff instead of
            // drawing the note above the card.
            const int displayRow = stringCount - 1
                - juce::jlimit(0, stringCount - 1, it->stringIndex);
            const float y = layoutFirstStringY + displayRow * layoutStringSpacing;

            drawNote(g, *it, x, y, noteRadius,
                     static_cast<int>(std::distance(notes.begin(), it)), nowMs,
                     targetStartBeat, capsuleEndBeat);

            // Slide: the line connects the two note heads only when the chart
            // stores a destination fret and the next note on the same string is
            // that destination. An open-ended slide keeps the short slash drawn
            // by drawSlide(); connecting it to an arbitrary next note would
            // wrongly turn it into a two-note slide.
            if (it->isSlide())
            {
                const TabNote* destination = nullptr;
                float destinationX = x;
                float destinationY = y;

                if (it->slideTargetFret >= 0)
                {
                    for (auto next = it + 1; next != notes.end(); ++next)
                    {
                        if (next->startBeat - it->startBeat > 8.0)
                            break;

                        if (next->stringIndex != it->stringIndex)
                            continue;

                        if (next->fret != it->slideTargetFret)
                            continue;

                        destination = &(*next);
                        destinationX = playheadX
                            + static_cast<float>((next->startBeat - playheadBeat)
                                                 * pixelsPerBeat);
                        destinationY = layoutFirstStringY
                            + static_cast<float>(stringCount - 1
                                - juce::jlimit(0, stringCount - 1, next->stringIndex))
                                * layoutStringSpacing;
                        break;
                    }
                }

                drawSlide(g, *it, x, y, noteRadius,
                          destination, destinationX, destinationY);
            }
        }
    }

    //==========================================================================
    // Playhead

    const float playheadTop = layoutFirstStringY - 12.0f;
    const float playheadHeight = layoutStringSpacing * static_cast<float>(juce::jmax(1, stringCount - 1)) + 24.0f;

    g.setColour(UiColors::accent.withAlpha(0.055f));
    g.fillRoundedRectangle(playheadX - 8.0f, playheadTop,
                           16.0f, playheadHeight, 8.0f);
    g.setColour(UiColors::accent.withAlpha(0.92f));
    g.fillRoundedRectangle(playheadX - 1.5f, playheadTop,
                           3.0f, playheadHeight, 1.5f);

    juce::Path triangle;
    triangle.addTriangle(playheadX - 7.0f, playheadTop - 7.0f,
                         playheadX + 7.0f, playheadTop - 7.0f,
                         playheadX, playheadTop + 4.0f);
    g.setColour(UiColors::accent);
    g.fillPath(triangle);

    //==========================================================================
    // Song progress: filled bar with elapsed / total time

    if (getHeight() >= 140)
    {
        const float barX = 24.0f;
        const float barW = static_cast<float>(getWidth()) - 48.0f;
        const float barY = static_cast<float>(getHeight()) - 28.0f;
        const float barH = 6.0f;

        const float staffBottom = layoutFirstStringY
            + layoutStringSpacing * static_cast<float>(juce::jmax(1, stringCount - 1)) + 8.0f;

        if (barW > 40.0f && barY > staffBottom + 2.0f)
        {
            const double clampedTotal = totalBeats > 0.0 ? totalBeats : 1.0;
            const double progress =
                juce::jlimit(0.0, 1.0, playheadBeat / clampedTotal);

            const double safeBpm = juce::jmax(1.0, bpm);
            const double elapsedSeconds =
                juce::jmax(0.0, playheadBeat) * 60.0 / safeBpm;
            const double totalSeconds = clampedTotal * 60.0 / safeBpm;

            g.setColour(UiColors::border);
            g.fillRoundedRectangle(barX, barY, barW, barH, barH * 0.5f);

            if (progress > 0.0)
            {
                g.setColour(UiColors::accent);
                g.fillRoundedRectangle(barX, barY,
                                       static_cast<float>(barW * progress),
                                       barH, barH * 0.5f);
            }

            g.setFont(GameUi::font(10.0f, true));

            g.setColour(UiColors::accent);
            g.drawText("BEAT " + juce::String(playheadBeat, 2),
                       juce::Rectangle<float>(barX, barY - 17.0f, barW, 14.0f),
                       juce::Justification::centredLeft, false);

            g.setColour(UiColors::muted);
            g.drawText(formatClock(elapsedSeconds)
                           + " / " + formatClock(totalSeconds)
                           + "   "
                           + juce::String(juce::roundToInt(progress * 100.0))
                           + "%",
                       juce::Rectangle<float>(barX, barY - 17.0f, barW, 14.0f),
                       juce::Justification::centredRight, false);
        }
    }

    juce::ignoreUnused(countInDisplayActive, countInDisplayCount);

    {
        const double paintMs =
            juce::Time::getMillisecondCounterHiRes() - paintStartMs;
        double previousMax = maxPaintMs.load(std::memory_order_relaxed);

        while (paintMs > previousMax
               && ! maxPaintMs.compare_exchange_weak(previousMax, paintMs,
                                                     std::memory_order_relaxed))
        {
        }
    }
}

//==============================================================================

void TablatureComponent::timerCallback()
{
    // Hit records cover the attack burst and the whole sustain. While the
    // playhead is inside a note the tablature compares the live pitch with the
    // note it belongs to: a matching pitch keeps the note white, a dropped one
    // turns it red, so it is visible whether the note was held to the end.
    if (! hitFlashes.empty())
    {
        const double now = juce::Time::getMillisecondCounterHiRes();

        for (auto& flash : hitFlashes)
        {
            if (flash.resolvedMs > 0.0)
                continue;

            const double length = flash.endBeat - flash.startBeat;
            const bool sustained = length >= 0.30
                && flash.noteIndex >= 0
                && flash.noteIndex < static_cast<int>(notes.size());

            if (! sustained)
            {
                // A staccato note has no sustain to judge: the white burst is
                // the whole result.
                if (now - flash.startMs > 400.0)
                    flash.resolvedMs = now;

                continue;
            }

            const auto& note = notes[static_cast<size_t>(flash.noteIndex)];

            // Slides and bends change pitch on purpose, so the detector cannot
            // hold a single MIDI note for them.
            if (note.isSlide() || note.hasBend())
                continue;

            if (playheadBeat > flash.startBeat && playheadBeat < flash.endBeat)
            {
                if (! flash.broken)
                {
                    if (liveMidiNote == note.midiNote)
                    {
                        flash.held = true;
                        flash.lastGoodMs = now;
                    }
                    else if (now - flash.lastGoodMs > 220.0)
                    {
                        // A short dropout (attack noise, a vibrato wobble) is
                        // tolerated; a real release is not. The break point is
                        // kept so the tablature can show how much was held.
                        flash.broken = true;
                        flash.brokenBeat = playheadBeat;
                    }
                }
            }
            else if (playheadBeat >= flash.endBeat)
            {
                flash.resolvedMs = now;
            }
        }

        hitFlashes.erase(
            std::remove_if(hitFlashes.begin(), hitFlashes.end(),
                           [this, now](const HitFlash& flash)
                           {
                               if (flash.resolvedMs > 0.0)
                                   return playheadBeat > flash.endBeat + 8.0
                                       && now - flash.resolvedMs > 400.0;

                               return now - flash.startMs > 12000.0;
                           }),
            hitFlashes.end());

        repaint();
    }

    if (!playheadRunning)
        return;

    // Adaptive repaint rate. The static-layer and fret-glyph caches made a
    // frame cheap enough for 120 Hz on this class of hardware; the faster
    // cadence halves the visible scroll step on 190+ BPM charts. The rate drops
    // back to 60 Hz when a frame consistently costs too much.
    if (++rateCheckTicks >= 60)
    {
        rateCheckTicks = 0;

        const double worstPaintMs =
            maxPaintMs.exchange(0.0, std::memory_order_relaxed);

        if (timerHz < 120 && worstPaintMs > 0.0 && worstPaintMs < 6.0)
        {
            timerHz = 120;
            startTimerHz(timerHz);
        }
        else if (timerHz > 60 && worstPaintMs > 12.0)
        {
            timerHz = 60;
            startTimerHz(timerHz);
        }
    }

    if (bpm <= 0.0)
        return;

    if (lastSyncTime.toMilliseconds() <= 0)
        return;

    const auto now = juce::Time::getCurrentTime();
    const double elapsedSeconds =
        static_cast<double>(now.toMilliseconds() - lastSyncTime.toMilliseconds()) / 1000.0;
    const double beatsPerSecond = bpm / 60.0;

    playheadBeat = syncedBeat + elapsedSeconds * beatsPerSecond;
    repaint();
}
