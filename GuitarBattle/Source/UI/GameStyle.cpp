#include "GameStyle.h"

#include <cmath>

namespace UiColors
{
    const juce::Colour background = juce::Colour::fromString("FF070B10");
    const juce::Colour bgSoft = juce::Colour::fromString("FF0B1119");
    const juce::Colour surface = juce::Colour::fromString("FF101821");
    const juce::Colour surface2 = juce::Colour::fromString("FF0D141D");
    const juce::Colour card = surface;
    // Borders use the site's translucent slate rather than plain white, so
    // panels read as the same material across web and desktop.
    const juce::Colour border = juce::Colour::fromString("298D9CAB");
    const juce::Colour borderStrong = juce::Colour::fromString("478D9CAB");
    const juce::Colour text = juce::Colour::fromString("FFE9EFF6");
    const juce::Colour secondaryText = juce::Colour::fromString("FF8D9CAB");
    const juce::Colour muted = secondaryText;
    const juce::Colour blue = juce::Colour::fromString("FFF3C451");
    const juce::Colour blueDark = juce::Colour::fromString("FF0B1119");
    const juce::Colour blueLight = surface2;
    const juce::Colour orange = juce::Colour::fromString("FFFFB703");
    const juce::Colour orangeLight = juce::Colour::fromString("FF1B2430");
    const juce::Colour green = juce::Colour::fromString("FF6EE7A8");
    const juce::Colour red = juce::Colour::fromString("FFFF7A7A");
    const juce::Colour info = juce::Colour::fromString("FF6DB7FF");
    // Design system v2 tokens: the accent stays the FretFight gold; the extra
    // neon ramp is available for secondary highlights only.
    const juce::Colour violet = juce::Colour::fromString("FF8B5CF6");
    const juce::Colour violetSoft = juce::Colour::fromString("FFA78BFA");
    const juce::Colour electric = juce::Colour::fromString("FF38BDF8");
    const juce::Colour teal = juce::Colour::fromString("FF2DD4BF");
    const juce::Colour gold = juce::Colour::fromString("FFF3C451");
    const juce::Colour accent = juce::Colour::fromString("FFF3C451");
    const juce::Colour accentStrong = juce::Colour::fromString("FFFFB703");
    const juce::Colour onAccent = juce::Colour::fromString("FF0B1119");
}

namespace GameUi
{
    // One tracking value for every label in the client: headings, eyebrow
    // captions, pills, buttons and body copy all share the same rhythm.
    static constexpr float textTracking = 0.0f;

    // Global typography scale. The application now opens full-screen, so every
    // label can be a little larger without losing the compact desktop layout.
    // Global type scale. All GameUi fonts pass through this multiplier, so the
    // whole client grows together with the layout constants below.
    static constexpr float fontScale = 1.28f;

    juce::Font font(float height, bool bold, float tracking)
    {
        return juce::Font(juce::FontOptions()
            .withName("Segoe UI")
            .withHeight(height * fontScale)
            .withStyle(bold ? "Bold" : "Regular")
            .withKerningFactor(tracking));
    }

    juce::Font heading(float height)
    {
        return font(height, true, textTracking);
    }

    juce::Font eyebrow(float height)
    {
        return font(height, true, textTracking);
    }

    void drawNeonGlow(juce::Graphics& g,
                      juce::Rectangle<float> area,
                      juce::Colour colour,
                      float radius,
                      float strength)
    {
        if (area.isEmpty() || strength <= 0.0f)
            return;

        // Three soft expanding layers: a wide faint halo, a mid ring and a
        // tight rim. Rounded rectangles keep the glow hugging the card.
        const float layers[3] = { 7.0f, 4.0f, 2.0f };
        const float alphas[3] = { 0.045f, 0.075f, 0.11f };

        for (int i = 0; i < 3; ++i)
        {
            g.setColour (colour.withAlpha (alphas[i] * strength));
            juce::Path path;
            path.addRoundedRectangle (area.expanded (layers[i]),
                                      radius + layers[i]);
            g.fillPath (path);
        }
    }

    void drawCard(juce::Graphics& g,
                  juce::Rectangle<float> area,
                  float radius,
                  bool glow)
    {
        if (area.isEmpty())
            return;

        if (glow)
            drawNeonGlow (g, area, UiColors::accent, radius, 0.9f);

        // The old black drop shadow read as a hard frame around the rounded
        // corners on the near-black page; the border and gradients separate
        // the card instead.

        // Same material as the web cabinet: a soft top-lit surface fading into
        // the page background, with a hairline slate border.
        juce::ColourGradient fill(
            UiColors::surface.withAlpha(0.96f), area.getX(), area.getY(),
            UiColors::background.withAlpha(0.96f), area.getX(), area.getBottom(),
            false);
        g.setGradientFill(fill);
        g.fillRoundedRectangle(area, radius);

        // Warm light from the top-left corner, matching the hub panels: the
        // card keeps the same colours but stops reading as a flat rectangle.
        {
            juce::ColourGradient sheen(
                UiColors::accent.withAlpha(0.05f), area.getX(), area.getY(),
                juce::Colours::transparentBlack,
                area.getX() + area.getWidth() * 0.62f,
                area.getY() + area.getHeight() * 0.55f, true);
            g.setGradientFill(sheen);
            g.fillRoundedRectangle(area, radius);
        }

        g.setColour(UiColors::border);
        g.drawRoundedRectangle(area, radius, 1.0f);

        g.setColour(juce::Colours::white.withAlpha(0.035f));
        g.drawLine(area.getX() + radius,
                   area.getY() + 1.0f,
                   area.getRight() - radius,
                   area.getY() + 1.0f,
                   1.0f);
    }

    void drawGlassCard(juce::Graphics& g,
                       juce::Rectangle<float> area,
                       float radius,
                       bool glow)
    {
        if (area.isEmpty())
            return;

        if (glow)
            drawNeonGlow (g, area, UiColors::accent, radius, 0.5f);

        g.setColour(juce::Colours::black.withAlpha(0.14f));
        g.fillRoundedRectangle(area.translated(0.0f, 2.0f), radius);

        juce::ColourGradient fill(
            UiColors::surface.withAlpha(0.56f), area.getX(), area.getY(),
            UiColors::background.withAlpha(0.34f), area.getX(), area.getBottom(),
            false);
        g.setGradientFill(fill);
        g.fillRoundedRectangle(area, radius);

        g.setColour(UiColors::border.withAlpha(0.70f));
        g.drawRoundedRectangle(area, radius, 1.0f);
    }

    void drawPill(juce::Graphics& g,
                  juce::Rectangle<float> area,
                  const juce::String& label,
                  juce::Colour colour,
                  bool filled)
    {
        if (area.isEmpty())
            return;

        g.setColour(colour.withAlpha(filled ? 0.20f : 0.08f));
        g.fillRoundedRectangle(area, area.getHeight() * 0.5f);
        g.setColour(colour.withAlpha(filled ? 0.60f : 0.32f));
        g.drawRoundedRectangle(area, area.getHeight() * 0.5f, 1.0f);

        g.setColour(colour);
        g.setFont(font(juce::jmax(8.5f, area.getHeight() * 0.34f), true, textTracking));
        g.drawFittedText(label,
                         area.reduced(area.getHeight() * 0.38f, 0.0f).toNearestInt(),
                         juce::Justification::centred, 1, 0.78f);
    }

    void drawBadge(juce::Graphics& g,
                   juce::Rectangle<float> area,
                   const juce::String& label,
                   juce::Colour colour)
    {
        if (area.isEmpty())
            return;

        const float radius = area.getHeight() * 0.5f;

        // Solid fill: these chips float over the tower artwork, where a
        // translucent pill washes out and the label stops reading.
        g.setColour(colour.withAlpha(0.94f));
        g.fillRoundedRectangle(area, radius);
        g.setColour(colour.brighter(0.45f).withAlpha(0.85f));
        g.drawRoundedRectangle(area.reduced(0.5f), radius, 1.0f);

        g.setColour(UiColors::onAccent);
        g.setFont(font(juce::jmax(8.5f, area.getHeight() * 0.34f), true, textTracking));
        g.drawFittedText(label,
                         area.reduced(area.getHeight() * 0.38f, 0.0f).toNearestInt(),
                         juce::Justification::centred, 1, 0.78f);
    }

    void drawEyebrow(juce::Graphics& g,
                     const juce::String& label,
                     juce::Rectangle<float> area,
                     juce::Colour colour)
    {
        g.setColour(colour);
        g.setFont(eyebrow(11.0f));
        g.drawText(label, area, juce::Justification::centredLeft, false);
    }

    void drawDivider(juce::Graphics& g,
                     float x1, float x2, float y,
                     float thickness)
    {
        g.setColour(UiColors::border);
        g.fillRect(juce::Rectangle<float>(x1, y, x2 - x1, thickness));
    }
}

//==============================================================================
GameLookAndFeel::GameLookAndFeel()
{
    setColourScheme(getDarkColourScheme());

    setColour(juce::TextButton::buttonColourId, UiColors::surface2);
    setColour(juce::TextButton::buttonOnColourId, UiColors::accent);
    setColour(juce::TextButton::textColourOffId, UiColors::text);
    setColour(juce::TextButton::textColourOnId, UiColors::onAccent);

    setColour(juce::Label::textColourId, UiColors::text);
    setColour(juce::Label::backgroundColourId, juce::Colours::transparentBlack);
    setColour(juce::Label::outlineColourId, juce::Colours::transparentBlack);

    setColour(juce::ComboBox::backgroundColourId, UiColors::surface2);
    setColour(juce::ComboBox::textColourId, UiColors::text);
    setColour(juce::ComboBox::outlineColourId, UiColors::border);
    setColour(juce::ComboBox::arrowColourId, UiColors::accent);
    setColour(juce::ComboBox::buttonColourId, UiColors::surface2);

    setColour(juce::PopupMenu::backgroundColourId, UiColors::surface);
    setColour(juce::PopupMenu::textColourId, UiColors::text);
    setColour(juce::PopupMenu::highlightedBackgroundColourId,
              UiColors::accent.withAlpha(0.14f));
    setColour(juce::PopupMenu::highlightedTextColourId, UiColors::accent);
    setColour(juce::PopupMenu::headerTextColourId, UiColors::muted);

    setColour(juce::Slider::backgroundColourId, UiColors::borderStrong);
    setColour(juce::Slider::trackColourId, UiColors::accent);
    setColour(juce::Slider::thumbColourId, UiColors::accent);
    setColour(juce::Slider::rotarySliderFillColourId, UiColors::accent);
    setColour(juce::Slider::rotarySliderOutlineColourId, UiColors::surface2);
    setColour(juce::Slider::textBoxTextColourId, UiColors::text);
    setColour(juce::Slider::textBoxBackgroundColourId, UiColors::surface2);
    setColour(juce::Slider::textBoxOutlineColourId, UiColors::border);
    setColour(juce::Slider::textBoxHighlightColourId,
              UiColors::accent.withAlpha(0.22f));

    setColour(juce::TextEditor::backgroundColourId, UiColors::surface2);
    setColour(juce::TextEditor::textColourId, UiColors::text);
    setColour(juce::TextEditor::outlineColourId, UiColors::border);
    setColour(juce::TextEditor::focusedOutlineColourId, UiColors::accent);
    setColour(juce::TextEditor::highlightColourId,
              UiColors::accent.withAlpha(0.25f));
    setColour(juce::TextEditor::highlightedTextColourId, UiColors::text);
    setColour(juce::TextEditor::shadowColourId, juce::Colours::transparentBlack);
    setColour(juce::CaretComponent::caretColourId, UiColors::accent);

    setColour(juce::AlertWindow::backgroundColourId, UiColors::surface);
    setColour(juce::AlertWindow::textColourId, UiColors::text);
    setColour(juce::AlertWindow::outlineColourId, UiColors::border);

    setColour(juce::ScrollBar::backgroundColourId, juce::Colours::transparentBlack);
    setColour(juce::ScrollBar::trackColourId, UiColors::surface2);
    setColour(juce::ScrollBar::thumbColourId, UiColors::borderStrong);

    setColour(juce::TooltipWindow::backgroundColourId, UiColors::surface);
    setColour(juce::TooltipWindow::textColourId, UiColors::text);
    setColour(juce::TooltipWindow::outlineColourId, UiColors::border);

    setColour(juce::ResizableWindow::backgroundColourId, UiColors::background);
    setColour(juce::DocumentWindow::backgroundColourId, UiColors::background);
    setColour(juce::ListBox::backgroundColourId, UiColors::surface);
    setColour(juce::ListBox::outlineColourId, UiColors::border);
    setColour(juce::ListBox::textColourId, UiColors::text);

    // The gold buttons carry a moving shine; the timer repaints only the
    // buttons this look-and-feel has drawn.
    startTimerHz(30);
}

void GameLookAndFeel::trackAnimatedButton(juce::Button& button,
                                          bool alwaysAnimate)
{
    for (auto& entry : animatedButtons)
    {
        if (entry.button.getComponent() == &button)
        {
            // A gold button keeps its shine; a dark one is promoted only
            // while it is hovered.
            entry.always = entry.always || alwaysAnimate;
            return;
        }
    }

    if (animatedButtons.size() >= 96)
        animatedButtons.erase(animatedButtons.begin());

    animatedButtons.push_back({ juce::Component::SafePointer<juce::Button>(&button),
                                alwaysAnimate });
}

void GameLookAndFeel::timerCallback()
{
    for (auto it = animatedButtons.begin(); it != animatedButtons.end();)
    {
        if (auto* button = it->button.getComponent())
        {
            const bool hovered = button->isMouseOverOrDragging(true);

            if (it->always || hovered)
            {
                if (button->isShowing())
                    button->repaint();
            }

            if (! it->always && ! hovered)
            {
                // A dark button stops animating as soon as the pointer leaves.
                it = animatedButtons.erase(it);
                continue;
            }

            ++it;
        }
        else
        {
            it = animatedButtons.erase(it);
        }
    }
}

juce::Font GameLookAndFeel::getTextButtonFont(juce::TextButton&, int buttonHeight)
{
    return GameUi::font(juce::jlimit(10.5f, 15.0f, static_cast<float>(buttonHeight) * 0.40f),
                        true, GameUi::textTracking);
}

juce::Font GameLookAndFeel::getLabelFont(juce::Label& label)
{
    const auto configured = label.getFont();
    if (configured.getHeight() > 0.0f)
        return configured;

    return GameUi::font(13.0f);
}

juce::Font GameLookAndFeel::getComboBoxFont(juce::ComboBox&)
{
    return GameUi::font(13.0f);
}

juce::Font GameLookAndFeel::getPopupMenuFont()
{
    return GameUi::font(14.0f);
}

juce::Font GameLookAndFeel::getAlertWindowFont()
{
    return GameUi::font(14.0f);
}

juce::Font GameLookAndFeel::getAlertWindowTitleFont()
{
    return GameUi::heading(22.0f);
}

juce::Font GameLookAndFeel::getAlertWindowMessageFont()
{
    return GameUi::font(14.0f);
}

juce::Font GameLookAndFeel::getSliderPopupFont(juce::Slider&)
{
    return GameUi::font(12.0f, true);
}

void GameLookAndFeel::drawButtonBackground(juce::Graphics& g,
                                           juce::Button& button,
                                           const juce::Colour& backgroundColour,
                                           bool shouldDrawButtonAsHighlighted,
                                           bool shouldDrawButtonAsDown)
{
    auto bounds = button.getLocalBounds().toFloat().reduced(0.5f);
    if (bounds.isEmpty())
        return;

    const float corner = juce::jmin(14.0f, bounds.getHeight() * 0.30f);
    const bool ghost = backgroundColour.getAlpha() < 8
        && !button.getToggleState();
    auto fill = button.getToggleState()
        ? button.findColour(juce::TextButton::buttonOnColourId)
        : backgroundColour;

    // Admin-panel button language: primary actions are a warm gold gradient
    // with dark ink (hover #ffd875, pressed #eab742, disabled #8d793f), while
    // secondary actions are a transparent outline over the dark surface.
    auto colourDistance = [] (juce::Colour a, juce::Colour b)
    {
        return std::abs (static_cast<int> (a.getRed())
                         - static_cast<int> (b.getRed()))
               + std::abs (static_cast<int> (a.getGreen())
                           - static_cast<int> (b.getGreen()))
               + std::abs (static_cast<int> (a.getBlue())
                           - static_cast<int> (b.getBlue()));
    };

    const bool primary = colourDistance (fill, UiColors::accent) < 90
                         || (button.getToggleState()
                             && colourDistance (
                                    button.findColour (juce::TextButton::buttonOnColourId),
                                    UiColors::accentStrong) < 90);

    if (primary)
    {
        if (! button.isEnabled())
        {
            g.setColour (juce::Colour (0xFF8D793F));
            g.fillRoundedRectangle (bounds, corner);
            g.setColour (UiColors::background.withAlpha (0.55f));
            g.drawRoundedRectangle (bounds, corner, 1.0f);
            return;
        }

        // Bright yellow gold, not orange: near-lemon at the top, saturated
        // gold at the bottom, over a darker amber lip. The lip is what gives
        // the button its depth instead of a flat fill.
        const juce::Colour topColour = shouldDrawButtonAsHighlighted
            ? juce::Colour (0xFFFFF08A)
            : juce::Colour (0xFFFFE45C);
        const juce::Colour bottomColour = shouldDrawButtonAsHighlighted
            ? juce::Colour (0xFFFFC81E)
            : juce::Colour (0xFFF3B400);
        const juce::Colour lipColour (0xFF9A5A00);

        const float lipHeight = juce::jlimit (3.0f, 7.0f,
                                              bounds.getHeight() * 0.14f);
        const float pressOffset = shouldDrawButtonAsDown ? lipHeight * 0.55f
                                                         : 0.0f;
        const auto bodyBounds = bounds.withTrimmedBottom (lipHeight)
                                      .translated (0.0f, pressOffset);

        // Depth: the base sits under the body and stays visible at the bottom.
        g.setColour (lipColour);
        g.fillRoundedRectangle (bounds, corner);

        juce::ColourGradient gradient (topColour,
                                       bodyBounds.getX(), bodyBounds.getY(),
                                       bottomColour,
                                       bodyBounds.getX(), bodyBounds.getBottom(),
                                       false);
        g.setGradientFill (gradient);
        g.fillRoundedRectangle (bodyBounds, corner);

        // Glossy cap, inner highlight and the Guitar-Hero shine sweep.
        {
            trackAnimatedButton (button, true);

            juce::Graphics::ScopedSaveState save (g);
            juce::Path clip;
            clip.addRoundedRectangle (bodyBounds, corner);
            g.reduceClipRegion (clip);

            juce::ColourGradient gloss (juce::Colours::white.withAlpha (0.52f),
                                        bodyBounds.getX(), bodyBounds.getY(),
                                        juce::Colours::white.withAlpha (0.0f),
                                        bodyBounds.getX(), bodyBounds.getCentreY(),
                                        false);
            g.setGradientFill (gloss);
            g.fillRect (bodyBounds.withHeight (bodyBounds.getHeight() * 0.55f));

            g.setColour (juce::Colours::white.withAlpha (0.70f));
            g.fillRoundedRectangle (bodyBounds.reduced (4.0f).withHeight (1.6f),
                                    0.8f);

            const double nowMs = juce::Time::getMillisecondCounterHiRes();
            constexpr double sweepMs = 2400.0;
            const float phase = static_cast<float> (
                std::fmod (nowMs, sweepMs) / sweepMs);
            const float travel = bodyBounds.getWidth() * 1.5f;
            const float bandX = bodyBounds.getX() - bodyBounds.getWidth() * 0.5f
                                + travel * phase;
            const float bandWidth = juce::jmax (16.0f,
                                                bodyBounds.getWidth() * 0.22f);
            const float skew = bodyBounds.getHeight() * 1.1f;

            juce::Path band;
            band.startNewSubPath (bandX, bodyBounds.getBottom());
            band.lineTo (bandX + skew, bodyBounds.getY());
            band.lineTo (bandX + skew + bandWidth, bodyBounds.getY());
            band.lineTo (bandX + bandWidth, bodyBounds.getBottom());
            band.closeSubPath();

            g.setColour (juce::Colours::white.withAlpha (0.24f));
            g.fillPath (band);
        }

        // Dark outline and the seam between the body and the lip.
        g.setColour (juce::Colours::black.withAlpha (0.85f));
        g.drawRoundedRectangle (bodyBounds, corner, 1.4f);

        g.setColour (lipColour.darker (0.35f).withAlpha (0.85f));
        g.drawLine (bodyBounds.getX() + 3.0f, bodyBounds.getBottom() + 0.5f,
                    bodyBounds.getRight() - 3.0f, bodyBounds.getBottom() + 0.5f,
                    1.0f);
        return;
    }

    if (fill.getAlpha() < 8)
        fill = UiColors::surface2;

    if (shouldDrawButtonAsDown)
        fill = fill.brighter (0.12f);
    else if (shouldDrawButtonAsHighlighted)
        fill = fill.brighter (0.08f);

    const bool enabled = button.isEnabled();

    if (! enabled)
        fill = fill.withMultipliedAlpha (0.55f);

    if (ghost && !shouldDrawButtonAsHighlighted && !shouldDrawButtonAsDown)
    {
        // Ghost buttons keep a faint outline so secondary actions stay visible.
        g.setColour (juce::Colours::white.withAlpha (0.03f));
        g.fillRoundedRectangle (bounds, corner);
        g.setColour (UiColors::borderStrong);
        g.drawRoundedRectangle (bounds, corner, 1.0f);
        return;
    }

    // Dark buttons use the same depth as the gold ones: a darker base lip, a
    // lit body and a subtle glossy cap. No animation here, so the rest of the
    // interface stays calm.
    const float lipHeight = juce::jlimit (2.5f, 6.0f,
                                          bounds.getHeight() * 0.14f);
    const float pressOffset = shouldDrawButtonAsDown ? lipHeight * 0.55f : 0.0f;
    const auto bodyBounds = bounds.withTrimmedBottom (lipHeight)
                                  .translated (0.0f, pressOffset);

    const auto lipColour = fill.darker (0.62f);
    const auto topColour = fill.brighter (shouldDrawButtonAsHighlighted
                                              ? 0.22f : 0.14f);
    const auto bottomColour = fill.darker (0.10f);

    g.setColour (lipColour.withAlpha (enabled ? 1.0f : 0.55f));
    g.fillRoundedRectangle (bounds, corner);

    juce::ColourGradient gradient (topColour,
                                   bodyBounds.getX(), bodyBounds.getY(),
                                   bottomColour,
                                   bodyBounds.getX(), bodyBounds.getBottom(),
                                   false);
    g.setGradientFill (gradient);
    g.fillRoundedRectangle (bodyBounds, corner);

    {
        juce::Graphics::ScopedSaveState save (g);
        juce::Path clip;
        clip.addRoundedRectangle (bodyBounds, corner);
        g.reduceClipRegion (clip);

        juce::ColourGradient gloss (juce::Colours::white.withAlpha (0.10f),
                                    bodyBounds.getX(), bodyBounds.getY(),
                                    juce::Colours::white.withAlpha (0.0f),
                                    bodyBounds.getX(), bodyBounds.getCentreY(),
                                    false);
        g.setGradientFill (gloss);
        g.fillRect (bodyBounds.withHeight (bodyBounds.getHeight() * 0.55f));

        g.setColour (juce::Colours::white.withAlpha (0.10f));
        g.fillRoundedRectangle (bodyBounds.reduced (3.0f).withHeight (1.0f),
                                0.5f);

        // The shine sweep is reserved for hover/press, so the rest of the
        // interface stays still.
        if (shouldDrawButtonAsHighlighted || shouldDrawButtonAsDown)
        {
            trackAnimatedButton (button, false);

            const double nowMs = juce::Time::getMillisecondCounterHiRes();
            constexpr double sweepMs = 2200.0;
            const float phase = static_cast<float> (
                std::fmod (nowMs, sweepMs) / sweepMs);
            const float travel = bodyBounds.getWidth() * 1.5f;
            const float bandX = bodyBounds.getX() - bodyBounds.getWidth() * 0.5f
                                + travel * phase;
            const float bandWidth = juce::jmax (14.0f,
                                                bodyBounds.getWidth() * 0.20f);
            const float skew = bodyBounds.getHeight() * 1.1f;

            juce::Path band;
            band.startNewSubPath (bandX, bodyBounds.getBottom());
            band.lineTo (bandX + skew, bodyBounds.getY());
            band.lineTo (bandX + skew + bandWidth, bodyBounds.getY());
            band.lineTo (bandX + bandWidth, bodyBounds.getBottom());
            band.closeSubPath();

            g.setColour (juce::Colours::white.withAlpha (0.10f));
            g.fillPath (band);
        }
    }

    g.setColour (UiColors::borderStrong.withAlpha (enabled ? 1.0f : 0.50f));
    g.drawRoundedRectangle (bodyBounds, corner, 1.0f);

    // Seam between the body and the lip.
    g.setColour (juce::Colours::black.withAlpha (0.45f));
    g.drawLine (bodyBounds.getX() + 2.5f, bodyBounds.getBottom() + 0.5f,
                bodyBounds.getRight() - 2.5f, bodyBounds.getBottom() + 0.5f,
                1.0f);

    if (button.getToggleState())
    {
        g.setColour (fill.brighter (0.50f).withAlpha (0.92f));
        g.drawRoundedRectangle (bodyBounds.reduced (1.0f), corner, 1.0f);
        g.fillRoundedRectangle (bodyBounds.getX() + 1.5f,
                                bodyBounds.getY() + 4.0f,
                                2.5f,
                                juce::jmax (4.0f, bodyBounds.getHeight() - 8.0f),
                                1.25f);
    }
}

void GameLookAndFeel::drawButtonText(juce::Graphics& g,
                                     juce::TextButton& button,
                                     bool,
                                     bool)
{
    if (button.getButtonText().isEmpty())
        return;

    const auto background = button.getToggleState()
        ? button.findColour(juce::TextButton::buttonOnColourId)
        : button.findColour(juce::TextButton::buttonColourId);
    const bool bright = background.getPerceivedBrightness() > 0.52f;

    auto colour = bright ? UiColors::onAccent : UiColors::text;
    if (!button.isEnabled())
        colour = UiColors::muted.withAlpha(0.65f);

    g.setColour(colour);
    g.setFont(getTextButtonFont(button, button.getHeight()));
    g.drawFittedText(button.getButtonText(),
                     button.getLocalBounds().reduced(7, 1),
                     juce::Justification::centred,
                     1,
                     0.76f);
}

void GameLookAndFeel::drawComboBox(juce::Graphics& g,
                                   int width, int height,
                                   bool isButtonDown,
                                   int, int, int, int,
                                   juce::ComboBox& box)
{
    auto bounds = juce::Rectangle<float>(0.0f, 0.0f,
                                         static_cast<float>(width),
                                         static_cast<float>(height)).reduced(0.5f);
    auto fill = box.findColour(juce::ComboBox::backgroundColourId);
    if (isButtonDown)
        fill = fill.darker(0.12f);
    else if (box.isMouseOver())
        fill = fill.brighter(0.05f);

    g.setColour(fill);
    g.fillRoundedRectangle(bounds, 10.0f);
    g.setColour(box.findColour(juce::ComboBox::outlineColourId));
    g.drawRoundedRectangle(bounds, 10.0f, 1.0f);

    juce::Path arrow;
    const float centreX = static_cast<float>(width) - 16.0f;
    const float centreY = static_cast<float>(height) * 0.5f;
    arrow.addTriangle(centreX - 4.5f, centreY - 2.0f,
                      centreX + 4.5f, centreY - 2.0f,
                      centreX, centreY + 3.0f);
    g.setColour(box.findColour(juce::ComboBox::arrowColourId));
    g.fillPath(arrow);
}

void GameLookAndFeel::positionComboBoxText(juce::ComboBox& box,
                                           juce::Label& label)
{
    label.setBounds(12, 1, box.getWidth() - 34, box.getHeight() - 2);
    label.setFont(getComboBoxFont(box));
    label.setJustificationType(juce::Justification::centredLeft);
}

int GameLookAndFeel::getSliderThumbRadius(juce::Slider&)
{
    return 7;
}

void GameLookAndFeel::drawLinearSlider(juce::Graphics& g,
                                       int x, int y, int width, int height,
                                       float sliderPos,
                                       float minSliderPos,
                                       float maxSliderPos,
                                       juce::Slider::SliderStyle style,
                                       juce::Slider& slider)
{
    juce::ignoreUnused(minSliderPos, maxSliderPos);

    const auto trackColour = slider.findColour(juce::Slider::backgroundColourId);
    const auto fillColour = slider.findColour(juce::Slider::trackColourId);
    const auto thumbColour = slider.findColour(juce::Slider::thumbColourId);

    if (style == juce::Slider::LinearHorizontal
        || style == juce::Slider::LinearBar)
    {
        const float trackY = static_cast<float>(y)
            + static_cast<float>(height) * 0.5f;
        const float trackHeight = 4.0f;
        const float trackLeft = static_cast<float>(x);
        const float trackWidth = static_cast<float>(width);

        g.setColour(trackColour);
        g.fillRoundedRectangle(trackLeft, trackY - trackHeight * 0.5f,
                               trackWidth, trackHeight, trackHeight * 0.5f);

        const float filled = juce::jlimit(0.0f, trackWidth,
                                          sliderPos - trackLeft);
        g.setColour(fillColour);
        g.fillRoundedRectangle(trackLeft, trackY - trackHeight * 0.5f,
                               filled, trackHeight, trackHeight * 0.5f);

        const float diameter = slider.isEnabled() ? 14.0f : 10.0f;
        const float left = sliderPos - diameter * 0.5f;
        const float top = trackY - diameter * 0.5f;
        g.setColour(juce::Colours::black.withAlpha(0.35f));
        g.fillEllipse(left + 0.8f, top + 1.2f, diameter, diameter);
        g.setColour(thumbColour.withAlpha(slider.isEnabled() ? 1.0f : 0.45f));
        g.fillEllipse(left, top, diameter, diameter);
        g.setColour(UiColors::background.withAlpha(0.52f));
        g.fillEllipse(left + diameter * 0.36f, top + diameter * 0.36f,
                      diameter * 0.28f, diameter * 0.28f);
        return;
    }

    if (style == juce::Slider::LinearVertical)
    {
        const float trackX = static_cast<float>(x)
            + static_cast<float>(width) * 0.5f;
        const float trackWidth = 4.0f;
        const float trackTop = static_cast<float>(y);
        const float trackHeight = static_cast<float>(height);

        g.setColour(trackColour);
        g.fillRoundedRectangle(trackX - trackWidth * 0.5f, trackTop,
                               trackWidth, trackHeight, trackWidth * 0.5f);

        const float filled = juce::jlimit(0.0f, trackHeight,
                                          trackTop + trackHeight - sliderPos);
        g.setColour(fillColour);
        g.fillRoundedRectangle(trackX - trackWidth * 0.5f,
                               sliderPos, trackWidth, filled,
                               trackWidth * 0.5f);

        const float diameter = slider.isEnabled() ? 14.0f : 10.0f;
        g.setColour(juce::Colours::black.withAlpha(0.35f));
        g.fillEllipse(trackX - diameter * 0.5f + 0.8f,
                      sliderPos - diameter * 0.5f + 1.2f,
                      diameter, diameter);
        g.setColour(thumbColour.withAlpha(slider.isEnabled() ? 1.0f : 0.45f));
        g.fillEllipse(trackX - diameter * 0.5f,
                      sliderPos - diameter * 0.5f,
                      diameter, diameter);
        return;
    }

    LookAndFeel_V4::drawLinearSlider(g, x, y, width, height, sliderPos,
                                     minSliderPos, maxSliderPos, style, slider);
}

void GameLookAndFeel::drawRotarySlider(juce::Graphics& g,
                                       int x, int y, int width, int height,
                                       float sliderPosProportional,
                                       float rotaryStartAngle,
                                       float rotaryEndAngle,
                                       juce::Slider& slider)
{
    const float radius = static_cast<float>(juce::jmin(width, height)) * 0.5f - 7.0f;
    const float centreX = static_cast<float>(x) + static_cast<float>(width) * 0.5f;
    const float centreY = static_cast<float>(y) + static_cast<float>(height) * 0.5f;
    const float angle = rotaryStartAngle
        + sliderPosProportional * (rotaryEndAngle - rotaryStartAngle);

    g.setColour(slider.findColour(juce::Slider::rotarySliderOutlineColourId));
    g.fillEllipse(centreX - radius - 2.0f, centreY - radius - 2.0f,
                  (radius + 2.0f) * 2.0f, (radius + 2.0f) * 2.0f);

    g.setColour(UiColors::surface2);
    g.fillEllipse(centreX - radius, centreY - radius,
                  radius * 2.0f, radius * 2.0f);
    g.setColour(UiColors::border);
    g.drawEllipse(centreX - radius, centreY - radius,
                  radius * 2.0f, radius * 2.0f, 1.0f);

    juce::Path track;
    track.addCentredArc(centreX, centreY, radius - 3.0f, radius - 3.0f,
                        0.0f, rotaryStartAngle, rotaryEndAngle, true);
    g.setColour(UiColors::borderStrong);
    g.strokePath(track, juce::PathStrokeType(3.0f,
                                             juce::PathStrokeType::curved,
                                             juce::PathStrokeType::rounded));

    if (angle > rotaryStartAngle + 0.01f)
    {
        juce::Path valueArc;
        valueArc.addCentredArc(centreX, centreY, radius - 3.0f, radius - 3.0f,
                               0.0f, rotaryStartAngle, angle, true);
        g.setColour(slider.findColour(juce::Slider::rotarySliderFillColourId));
        g.strokePath(valueArc, juce::PathStrokeType(3.0f,
                                                    juce::PathStrokeType::curved,
                                                    juce::PathStrokeType::rounded));
    }

    const juce::Point<float> thumb(
        centreX + (radius - 3.0f) * std::cos(angle),
        centreY + (radius - 3.0f) * std::sin(angle));

    g.setColour(juce::Colours::black.withAlpha(0.35f));
    g.fillEllipse(thumb.x - 7.0f, thumb.y - 6.0f, 14.0f, 14.0f);
    g.setColour(slider.findColour(juce::Slider::thumbColourId));
    g.fillEllipse(thumb.x - 5.5f, thumb.y - 5.5f, 11.0f, 11.0f);

    g.setColour(UiColors::background.withAlpha(0.55f));
    g.fillEllipse(centreX - 2.0f, centreY - 2.0f, 4.0f, 4.0f);
}

int GameLookAndFeel::getDefaultScrollbarWidth()
{
    return 9;
}

void GameLookAndFeel::drawScrollbar(juce::Graphics& g,
                                    juce::ScrollBar&,
                                    int x, int y, int width, int height,
                                    bool isScrollbarVertical,
                                    int thumbStartPosition, int thumbSize,
                                    bool isMouseOver, bool isMouseDown)
{
    if (isScrollbarVertical)
    {
        const float trackX = static_cast<float>(x)
            + static_cast<float>(width) * 0.5f - 2.0f;
        g.setColour(UiColors::surface2);
        g.fillRoundedRectangle(trackX, static_cast<float>(y) + 2.0f,
                               4.0f, static_cast<float>(height) - 4.0f, 2.0f);
        g.setColour(UiColors::borderStrong.withAlpha(
            isMouseDown ? 0.95f : (isMouseOver ? 0.80f : 0.62f)));
        g.fillRoundedRectangle(trackX,
                               static_cast<float>(thumbStartPosition),
                               4.0f, static_cast<float>(thumbSize), 2.0f);
    }
    else
    {
        const float trackY = static_cast<float>(y)
            + static_cast<float>(height) * 0.5f - 2.0f;
        g.setColour(UiColors::surface2);
        g.fillRoundedRectangle(static_cast<float>(x) + 2.0f, trackY,
                               static_cast<float>(width) - 4.0f, 4.0f, 2.0f);
        g.setColour(UiColors::borderStrong.withAlpha(
            isMouseDown ? 0.95f : (isMouseOver ? 0.80f : 0.62f)));
        g.fillRoundedRectangle(static_cast<float>(thumbStartPosition),
                               trackY, static_cast<float>(thumbSize), 4.0f, 2.0f);
    }
}

void GameLookAndFeel::fillTextEditorBackground(juce::Graphics& g,
                                               int width, int height,
                                               juce::TextEditor& editor)
{
    g.setColour(editor.findColour(juce::TextEditor::backgroundColourId));
    g.fillRoundedRectangle(juce::Rectangle<float>(
        0.0f, 0.0f, static_cast<float>(width), static_cast<float>(height)).reduced(1.0f),
        10.0f);
}

void GameLookAndFeel::drawTextEditorOutline(juce::Graphics& g,
                                            int width, int height,
                                            juce::TextEditor& editor)
{
    const bool focused = editor.hasKeyboardFocus(true);
    g.setColour(focused
        ? editor.findColour(juce::TextEditor::focusedOutlineColourId)
        : editor.findColour(juce::TextEditor::outlineColourId));
    g.drawRoundedRectangle(juce::Rectangle<float>(
        0.5f, 0.5f, static_cast<float>(width) - 1.0f,
        static_cast<float>(height) - 1.0f),
        10.0f, focused ? 1.5f : 1.0f);
}

void GameLookAndFeel::drawPopupMenuBackground(juce::Graphics& g,
                                              int width, int height)
{
    g.fillAll(UiColors::surface);
    g.setColour(UiColors::border);
    g.drawRect(0, 0, width, height);
}

void GameLookAndFeel::drawTooltip(juce::Graphics& g,
                                  const juce::String& text,
                                  int width, int height)
{
    auto bounds = juce::Rectangle<float>(0.0f, 0.0f,
                                         static_cast<float>(width),
                                         static_cast<float>(height)).reduced(0.5f);
    g.setColour(UiColors::surface);
    g.fillRoundedRectangle(bounds, 8.0f);
    g.setColour(UiColors::border);
    g.drawRoundedRectangle(bounds, 8.0f, 1.0f);
    g.setColour(UiColors::text);
    g.setFont(GameUi::font(12.0f));
    g.drawFittedText(text, bounds.toNearestInt().reduced(8, 3),
                     juce::Justification::centredLeft, 3);
}

int GameLookAndFeel::getAlertWindowButtonHeight()
{
    return 36;
}

void GameLookAndFeel::drawAlertBox(juce::Graphics& g,
                                   juce::AlertWindow& alert,
                                   const juce::Rectangle<int>& textArea,
                                   juce::TextLayout& textLayout)
{
    auto bounds = alert.getLocalBounds().toFloat();
    g.fillAll(UiColors::background);

    auto card = bounds.reduced(1.0f);
    g.setColour(UiColors::surface);
    g.fillRoundedRectangle(card, 18.0f);
    g.setColour(UiColors::borderStrong);
    g.drawRoundedRectangle(card, 18.0f, 1.0f);

    g.setColour(UiColors::accent);
    g.fillRoundedRectangle(card.getX() + 22.0f,
                           card.getY() + 22.0f,
                           4.0f, 26.0f, 2.0f);

    g.setColour(alert.findColour(juce::AlertWindow::textColourId));
    textLayout.draw(g, textArea.toFloat().reduced(10.0f, 5.0f));
}
