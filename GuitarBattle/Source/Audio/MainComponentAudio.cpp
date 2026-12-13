#include "../MainComponent.h"

#include "PitchDetectionThread.h"

#include <algorithm>
#include <cmath>
#include <functional>
#include <future>
#include <limits>
#include <vector>

// Audio-only implementation for MainComponent. Everything here runs on the
// message thread except prepareToPlay()/getNextAudioBlock()/releaseResources(),
// which must remain realtime-safe.

// Forward declaration: the implementation is located later in this file.
static juce::AudioBuffer<float> makePitchPreservingTimeStretch(
    const juce::AudioBuffer<float>& source, double speedRatio);

void MainComponent::setPreferredMicChannel(int channel)
{
    if (channel >= 0 && ! ensureInputChannelEnabled (channel))
        channel = -1;

    preferredMicChannel.store (channel, std::memory_order_relaxed);

    if (auto* settings = appProperties.getUserSettings())
    {
        settings->setValue ("MicInputChannel", channel);
        settings->saveIfNeeded();
    }
}

void MainComponent::refreshDeviceLatency()
{
    auto* device = deviceManager.getCurrentAudioDevice();

    if (device == nullptr)
    {
        deviceInputLatencyMs.store (0.0, std::memory_order_relaxed);
        deviceOutputLatencyMs.store (0.0, std::memory_order_relaxed);
        return;
    }

    const double sampleRate = device->getCurrentSampleRate();

    if (sampleRate <= 0.0)
        return;

    // JUCE reports driver latency in samples. Some drivers report 0 even
    // though one block is still in flight, so the block size is a floor.
    const int bufferSamples = juce::jmax (1, device->getCurrentBufferSizeSamples());
    const int inputSamples = juce::jmax (device->getInputLatencyInSamples(),
                                         bufferSamples);
    const int outputSamples = juce::jmax (device->getOutputLatencyInSamples(),
                                          bufferSamples);

    deviceInputLatencyMs.store (inputSamples * 1000.0 / sampleRate,
                                std::memory_order_relaxed);
    deviceOutputLatencyMs.store (outputSamples * 1000.0 / sampleRate,
                                 std::memory_order_relaxed);
}

void MainComponent::setTimingOffsetMs(int offsetMs)
{
    const int clamped = juce::jlimit (-200, 200, offsetMs);

    timingOffsetMs.store (clamped, std::memory_order_relaxed);

    if (auto* settings = appProperties.getUserSettings())
    {
        settings->setValue ("TimingOffsetMs", clamped);
        settings->saveIfNeeded();
    }
}

uint64_t MainComponent::getScoringLatencySamples(double sampleRate) const
{
    if (sampleRate <= 0.0)
        return 0;

    // Round trip from "the player hears the chart" to "the attack appears in
    // the input buffer":
    //   * output latency - the rendered block reaches the speakers later;
    //   * input latency  - the captured attack is indexed later in the device
    //     timeline than it physically happened.
    // Subtracting both makes a note played to the music land on its chart
    // position even with a 1024/2048-sample buffer. The manual offset trims
    // drivers whose report is too small or too large (hidden buffers,
    // Bluetooth).
    const double latencyMs =
        deviceOutputLatencyMs.load (std::memory_order_relaxed)
        + deviceInputLatencyMs.load (std::memory_order_relaxed)
        + static_cast<double> (timingOffsetMs.load (std::memory_order_relaxed));

    const double clampedMs = juce::jlimit (0.0, 500.0, latencyMs);

    return static_cast<uint64_t> (
        std::llround (clampedMs * sampleRate / 1000.0));
}

juce::String MainComponent::getLatencyDiagnosticsText() const
{
    const double in = deviceInputLatencyMs.load (std::memory_order_relaxed);
    const double out = deviceOutputLatencyMs.load (std::memory_order_relaxed);
    const int offset = timingOffsetMs.load (std::memory_order_relaxed);

    if (in <= 0.0 && out <= 0.0)
        return "Device latency not reported - raise TIMING OFFSET if hits are late";

    juce::String text;
    text << "OUT " << juce::String (out, 1) << " ms / IN "
         << juce::String (in, 1) << " ms - scoring compensates "
         << juce::String (juce::jmax (0.0, out + in + static_cast<double> (offset)), 1)
         << " ms";
    return text;
}

juce::String MainComponent::getVoiceStatusText()
{
    auto* device = deviceManager.getCurrentAudioDevice();

    if (device == nullptr)
        return "MIC: no audio device";

    const auto names = device->getInputChannelNames();

    if (names.isEmpty())
        return "MIC: no input on this device - choose an interface above";

    juce::String text = "MIC: ";
    const int mic = preferredMicChannel.load (std::memory_order_relaxed);

    if (mic < 0)
    {
        text << "same as guitar";
    }
    else if (mic < names.size() && names[mic].trim().isNotEmpty())
    {
        text << names[mic].trim();
    }
    else if (mic < names.size())
    {
        text << "Input " << (mic + 1);
    }
    else
    {
        // The saved hardware channel does not exist on the current device
        // (for example a 1-input headset after an 8-input interface).
        // Capture already falls back to the guitar channel.
        text << "same as guitar";
    }

    auto db = [] (float value)
    {
        return juce::String (juce::Decibels::gainToDecibels (value, -60.0f), 1);
    };

    text << "   IN " << db (voiceChat != nullptr ? voiceChat->getInputLevel() : 0.0f)
         << " dB   OUT " << db (voiceChat != nullptr ? voiceChat->getOutputLevel() : 0.0f)
         << " dB";

    if (voiceChat != nullptr && voiceChat->isStarted())
    {
        if (! voiceChat->isEnabled())
            text << "   MIC OFF";

        if (voiceChat->isPeerActive())
            text << "   P2P";
        else
            text << "   TX " << voiceChat->getSentChunks()
                 << " / RX " << voiceChat->getReceivedChunks();

        const int relayStatus = voiceChat->getLastHttpStatus();

        if (relayStatus != 0 && relayStatus != 200)
            text << "   RELAY HTTP " << relayStatus;
    }

    return text;
}

void MainComponent::setLobbyVoiceChat (bool shouldBeEnabled)
{
    if (voiceChat == nullptr)
        voiceChat = std::make_unique<VoiceChat>();

    if (! shouldBeEnabled)
    {
        voiceChat->setEnabled (false);
        return;
    }

    if (activeVoiceLobbyId.isEmpty() || onlineAccessToken.isEmpty())
        return;

    if (! voiceChat->isStarted())
        voiceChat->start (activeVoiceLobbyId, onlineAccessToken);

    voiceChat->setEnabled (true);
}

void MainComponent::setLobbyMicrophoneEnabled (bool shouldBeEnabled)
{
    // The call itself is connected automatically when the room opens. The
    // room button is a microphone mute, not a transport switch.
    if (voiceChat != nullptr)
        voiceChat->setEnabled (shouldBeEnabled);
}

void MainComponent::stopLobbyVoiceChat()
{
    if (voiceChat != nullptr)
        voiceChat->stop();

    activeVoiceLobbyId.clear();
}

void MainComponent::setPreferredInputChannel(int channel)
{
    if (channel >= 0 && ! ensureInputChannelEnabled(channel))
        channel = -1;

    preferredInputChannel.store(channel, std::memory_order_relaxed);

    if (auto* settings = appProperties.getUserSettings())
    {
        settings->setValue("InputChannel", channel);
        settings->saveIfNeeded();
    }

    // Do not rebuild the combo from inside its own onChange callback. Defer
    // the refresh so the "(off)" marker disappears once the device reopens.
    juce::Component::SafePointer<MainComponent> safeThis(this);

    juce::MessageManager::callAsync(
        [safeThis]
        {
            if (auto* self = safeThis.getComponent())
                self->refreshGuitarInputCombo();
        });
}

void MainComponent::setInputSensitivity(float normalised)
{
    normalised = juce::jlimit(0.0f, 1.0f, normalised);
    inputSensitivity.store(normalised, std::memory_order_relaxed);

    if (auto* settings = appProperties.getUserSettings())
    {
        settings->setValue("InputSensitivity", static_cast<double>(normalised));
        settings->saveIfNeeded();
    }

    if (inputMonitor != nullptr)
        inputMonitor->setSensitivityNormalised(normalised);
}

void MainComponent::setGuitarInputOnly(bool only)
{
    guitarInputOnly.store(only, std::memory_order_relaxed);

    if (auto* settings = appProperties.getUserSettings())
    {
        settings->setValue("GuitarInputOnly", only);
        settings->saveIfNeeded();
    }
}

void MainComponent::updateInputMonitor()
{
    if (inputMonitor == nullptr)
        return;

    const float rms = inputMeterRms.load(std::memory_order_relaxed);
    const float peak = inputMeterPeak.load(std::memory_order_relaxed);
    const int clips = inputClipEvents.load(std::memory_order_relaxed);

    const bool noteActive = noteOn.load(std::memory_order_relaxed)
        && lastPitch > minDetectedPitchHz
        && lastPitch <= maxDetectedPitchHz;

    juce::String noteName;

    if (noteActive)
        noteName = pitchDetector.frequencyToNote(lastPitch);

    inputMonitor->updateMeter(rms, peak, clips, noteActive, noteName,
                              noteActive ? lastPitch : 0.0);
    inputMonitor->tick();
}

bool MainComponent::ensureInputChannelEnabled(int hardwareChannel)
{
    if (hardwareChannel < 0
        || hardwareChannel >= static_cast<int>(activeInputHardwareChannels.size()))
        return false;

    auto* device = deviceManager.getCurrentAudioDevice();

    if (device == nullptr)
        return false;

    const auto names = device->getInputChannelNames();

    if (hardwareChannel >= names.size())
        return false;

    const auto active = device->getActiveInputChannels();
    auto setup = deviceManager.getAudioDeviceSetup();
    const auto previousSetup = setup;

    auto mask = setup.useDefaultInputChannels
        ? active
        : setup.inputChannels;

    if (mask[hardwareChannel])
        return true;

    mask.setBit(hardwareChannel, true);

    setup.inputChannels = mask;
    setup.useDefaultInputChannels = false;

    if (deviceManager.setAudioDeviceSetup(setup, true).isNotEmpty())
    {
        // The driver refused the wider channel set. Restore the previous
        // setup so the app keeps working with the channels it had.
        deviceManager.setAudioDeviceSetup(previousSetup, true);
        return false;
    }

    return true;
}

void MainComponent::changeListenerCallback(juce::ChangeBroadcaster* source)
{
    if (source == &deviceManager)
    {
        refreshGuitarInputCombo();

        // Buffer size and sample rate both change the reported latency; the
        // scoring thread reads the cached milliseconds, never the device.
        refreshDeviceLatency();

        // Sample rate / block size may have changed (device switch, buffer
        // size selection, driver restart). The VST host reloads the plugin
        // asynchronously when the configuration differs.
        if (auto* device = deviceManager.getCurrentAudioDevice())
            vstHost.prepareForDevice(device->getCurrentSampleRate(),
                                     device->getCurrentBufferSizeSamples());
    }
}

void MainComponent::startAudioDevice(const juce::XmlElement* savedState)
{
    setAudioChannels(32, 2, savedState);
    audioDeviceStarted = true;

    // Always make every available hardware input active. The saved device
    // state may contain a narrower mask from an older build or from the
    // device selector; the guitar may be plugged into any input, so the
    // client must be able to see all of them.
    if (auto* device = deviceManager.getCurrentAudioDevice())
    {
        const int availableInputs = device->getInputChannelNames().size();
        const int activeInputs =
            device->getActiveInputChannels().countNumberOfSetBits();

        if (availableInputs > activeInputs && availableInputs > 0)
        {
            auto setup = deviceManager.getAudioDeviceSetup();
            setup.inputChannels.clear();
            setup.inputChannels.setRange(
                0,
                juce::jmin(availableInputs, 32),
                true);
            setup.useDefaultInputChannels = false;

            // If the driver refuses the wider channel set, restore the
            // previously saved device setup instead of leaving the app
            // without an audio device.
            if (deviceManager.setAudioDeviceSetup(setup, true).isNotEmpty())
                deviceManager.initialise(32, 2, savedState, true);
        }
    }

    // The plugin must be prepared for the real device configuration. This runs
    // after setAudioChannels(), so prepareToPlay() has already been called and
    // the plugin is never prepared from the audio callback.
    if (auto* device = deviceManager.getCurrentAudioDevice())
        vstHost.prepareForDevice(device->getCurrentSampleRate(),
                                 device->getCurrentBufferSizeSamples());

    refreshDeviceLatency();
    refreshGuitarInputCombo();
}

void MainComponent::prepareExternalAudioForSpeed(double speedPercentToUse)
{
    const double ratio = juce::jlimit(0.5, 1.2, speedPercentToUse / 100.0);

    // Render all loaded stems concurrently: the four time-stretches are
    // independent and this cuts the tempo-change wait roughly fourfold.
    std::vector<std::future<std::shared_ptr<juce::AudioBuffer<float>>>> jobs;
    jobs.reserve(externalAudioTracks.size());

    for (auto& track : externalAudioTracks)
    {
        if (!track.loaded.load(std::memory_order_acquire)
            || track.audio.getNumSamples() <= 0)
        {
            std::atomic_store(&track.playbackAudio,
                              std::shared_ptr<juce::AudioBuffer<float>>{});
            continue;
        }

        auto& source = track.audio;
        jobs.push_back(std::async(std::launch::async,
            [&source, ratio]()
            {
                return std::make_shared<juce::AudioBuffer<float>>(
                    makePitchPreservingTimeStretch(source, ratio));
            }));
    }

    // Swap the finished buffers in only after every stem is ready, so the
    // audio thread never sees a half-updated set of tracks.
    size_t jobIndex = 0;

    for (auto& track : externalAudioTracks)
    {
        if (!track.loaded.load(std::memory_order_acquire)
            || track.audio.getNumSamples() <= 0)
            continue;

        std::atomic_store(&track.playbackAudio, jobs[jobIndex].get());
        ++jobIndex;
    }

    DBG("Instrumental audio pitch-preserving time stretch prepared: speed=" + juce::String(speedPercentToUse, 0)
        + "% (WSOLA; pitch preserved approximately)");
}

void MainComponent::appendAudioDebugLog(const juce::String& line) const
{
    const auto directory = juce::File::getSpecialLocation(
        juce::File::userApplicationDataDirectory).getChildFile("GuitarBattle");

    directory.createDirectory();

    directory.getChildFile("audio-debug.log")
        .appendText(juce::Time::getCurrentTime().toString(true, true)
                    + "  " + line + "\n");
}

void MainComponent::loadGuitarSampleBank(const juce::File& assetsRoot)
{
    guitarSamplesLoaded.store(false, std::memory_order_relaxed);
    guitarSampleRegions.clear();
    guitarRegionForMidi.fill(-1);
    deadNoteSampleLoaded.store(false, std::memory_order_relaxed);
    deadNoteSample.setSize(0, 0);

    // The bank lives in the server-hosted sound pack.  No local Sounds folder
    // or absolute development path is consulted.
    const auto bankDirectory = assetsRoot.getChildFile("guitar");

    if (! bankDirectory.isDirectory())
    {
        DBG("GUITAR SAMPLES: server sound pack is not available; using the built-in fallback tone.");
        return;
    }

    // Dead-note (X) sound: a recorded string snap, mixed by the audio callback
    // instead of a pitched note. Loaded into a preallocated buffer here, so the
    // realtime path never decodes or allocates.
    {
        const auto deadFile = bankDirectory.getChildFile("dead-note.mp3");

        if (deadFile.existsAsFile())
        {
            std::unique_ptr<juce::AudioFormatReader> reader(
                audioFormatManager.createReaderFor(deadFile));

            if (reader != nullptr && reader->lengthInSamples > 0
                && reader->sampleRate > 0.0)
            {
                const int deadChannels = juce::jlimit(1, 2, static_cast<int>(reader->numChannels));
                const int deadSamples = static_cast<int>(juce::jmin<int64_t>(
                    reader->lengthInSamples,
                    static_cast<int64_t>(reader->sampleRate * 3.0)));

                deadNoteSample.setSize(deadChannels, deadSamples);
                deadNoteSample.clear();

                if (deadSamples > 0
                    && reader->read(&deadNoteSample, 0, deadSamples, 0, true, true))
                {
                    deadNoteSampleLoaded.store(true, std::memory_order_release);
                    DBG("GUITAR SAMPLES: dead-note sample loaded ("
                        + juce::String(deadSamples) + " samples, "
                        + juce::String(reader->sampleRate) + " Hz)");
                }
                else
                {
                    deadNoteSample.setSize(0, 0);
                }
            }
        }
        else
        {
            DBG("GUITAR SAMPLES: dead-note.mp3 is missing from the sound pack");
        }
    }

    juce::Array<juce::File> sfzFiles;
    bankDirectory.findChildFiles(sfzFiles, juce::File::findFiles, false, "*.sfz");
    if (sfzFiles.isEmpty())
    {
        DBG("GUITAR SAMPLES: no .sfz file in " + bankDirectory.getFullPathName());
        return;
    }

    // Prefer the compact FreePats bank if both full and small variants are present.
    juce::File sfzFile = sfzFiles.getFirst();
    for (const auto& file : sfzFiles)
    {
        if (file.getFileName().containsIgnoreCase("small"))
        {
            sfzFile = file;
            break;
        }
    }

    struct PendingRegion
    {
        juce::String samplePath;
        int rootKey = 60;
        int lowKey = 0;
        int highKey = 127;
        double loopStart = -1.0;
        double loopEnd = -1.0;
        bool looping = false;
    };

    std::vector<PendingRegion> pending;
    bool groupLooping = false;
    int currentRegion = -1;
    const auto lines = juce::StringArray::fromLines(sfzFile.loadFileAsString());

    for (auto line : lines)
    {
        line = line.trim();
        if (line.isEmpty() || line.startsWith("//"))
            continue;

        if (line.startsWithIgnoreCase("<group>"))
        {
            currentRegion = -1;
            groupLooping = false;
            continue;
        }
        if (line.startsWithIgnoreCase("<region>"))
        {
            PendingRegion region;
            region.looping = groupLooping;
            pending.push_back(region);
            currentRegion = static_cast<int>(pending.size()) - 1;
            continue;
        }

        // SFZ opcodes are whitespace-separated key=value pairs.
        std::istringstream stream(line.toStdString());
        std::string token;
        while (stream >> token)
        {
            const auto separator = token.find('=');
            if (separator == std::string::npos)
                continue;
            const auto key = juce::String(token.substr(0, separator)).trim();
            const auto value = juce::String(token.substr(separator + 1)).trim().unquoted();

            if (key == "loop_mode")
            {
                groupLooping = value == "loop_continuous";
                if (currentRegion >= 0)
                    pending[static_cast<size_t>(currentRegion)].looping = groupLooping;
                continue;
            }
            if (currentRegion < 0)
                continue;

            auto& region = pending[static_cast<size_t>(currentRegion)];
            if (key == "sample") region.samplePath = value;
            else if (key == "pitch_keycenter" || key == "key") region.rootKey = value.getIntValue();
            else if (key == "lokey") region.lowKey = value.getIntValue();
            else if (key == "hikey") region.highKey = value.getIntValue();
            else if (key == "loop_start") region.loopStart = static_cast<double>(value.getLargeIntValue());
            else if (key == "loop_end") region.loopEnd = static_cast<double>(value.getLargeIntValue());
        }
    }

    for (const auto& source : pending)
    {
        if (source.samplePath.isEmpty())
            continue;

        auto sampleFile = sfzFile.getParentDirectory().getChildFile(source.samplePath.replaceCharacter('\\', '/'));
        if (!sampleFile.existsAsFile())
        {
            DBG("GUITAR SAMPLES: missing sample " + sampleFile.getFullPathName());
            continue;
        }

        std::unique_ptr<juce::AudioFormatReader> reader(audioFormatManager.createReaderFor(sampleFile));
        if (reader == nullptr || reader->lengthInSamples <= 0 || reader->lengthInSamples > 10000000)
            continue;

        GuitarSampleRegion loaded;
        loaded.sourceSampleRate = reader->sampleRate;
        loaded.rootKey = juce::jlimit(0, 127, source.rootKey);
        loaded.lowKey = juce::jlimit(0, 127, source.lowKey);
        loaded.highKey = juce::jlimit(loaded.lowKey, 127, source.highKey);
        loaded.loopStart = source.loopStart;
        loaded.loopEnd = source.loopEnd;
        loaded.looping = source.looping && source.loopStart >= 0.0 && source.loopEnd > source.loopStart;
        const int channelsToLoad = juce::jlimit(1, 2, static_cast<int>(reader->numChannels));
        loaded.audio.setSize(channelsToLoad, static_cast<int>(reader->lengthInSamples));
        reader->read(&loaded.audio, 0, static_cast<int>(reader->lengthInSamples), 0, true, true);
        guitarSampleRegions.push_back(std::move(loaded));
    }

    for (int midi = 0; midi < 128; ++midi)
    {
        int bestRegion = -1;
        int bestDistance = 1000;
        for (size_t i = 0; i < guitarSampleRegions.size(); ++i)
        {
            const auto& region = guitarSampleRegions[i];
            if (midi < region.lowKey || midi > region.highKey)
                continue;
            const int distance = std::abs(midi - region.rootKey);
            if (distance < bestDistance)
            {
                bestDistance = distance;
                bestRegion = static_cast<int>(i);
            }
        }
        guitarRegionForMidi[static_cast<size_t>(midi)] = bestRegion;
    }

    const bool anyMappedNote = std::any_of(guitarRegionForMidi.begin(), guitarRegionForMidi.end(),
                                            [](int index) { return index >= 0; });
    guitarSamplesLoaded.store(anyMappedNote, std::memory_order_release);
    DBG("GUITAR SAMPLES: " + juce::String(static_cast<int>(guitarSampleRegions.size()))
        + " regions loaded from " + sfzFile.getFileName()
        + (anyMappedNote ? " (ready)" : " (no mapped notes)"));
}

void MainComponent::loadBackingSampleBanks(const juce::File& assetsRoot)
{
    DBG("BACKING DRUM WAV BUILD: 2026-10-13-v6");
    for (auto& loaded : backingSamplesLoaded)
        loaded.store(false, std::memory_order_relaxed);
    for (auto& regions : backingSampleRegions)
        regions.clear();
    for (auto& map : backingSampleMap)
        map.fill(-1);

    if (! assetsRoot.isDirectory())
    {
        DBG("BACKING: server sound pack is not available; using procedural fallbacks.");
        return;
    }

    auto midiKey = [](juce::String value) -> int
    {
        value = value.trim().toUpperCase();
        if (value.isEmpty()) return -1;
        if (value.containsOnly("0123456789-")) return juce::jlimit(0, 127, value.getIntValue());
        static const char* names[] = { "C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B" };
        // SFZ commonly spells flats (Db, Eb, Gb, Ab, Bb) as well as sharps.
        value = value.replace("DB", "C#").replace("EB", "D#").replace("GB", "F#")
                     .replace("AB", "G#").replace("BB", "A#");
        int octaveStart = value.length() - 1;
        while (octaveStart >= 0 && juce::CharacterFunctions::isDigit(value[octaveStart])) --octaveStart;
        if (octaveStart == value.length() - 1) return -1;
        const int octave = value.substring(octaveStart + 1).getIntValue();
        const auto pitch = value.substring(0, octaveStart + 1);
        for (int n = 0; n < 12; ++n)
            if (pitch == names[n]) return juce::jlimit(0, 127, (octave + 1) * 12 + n);
        return -1;
    };

    // Load the dedicated one-shot drum kit from the server sound pack.
    // GM MIDI drum notes are mapped to these WAVs; no pitch-shifting is applied.
    {
        const auto drumsDirectory = assetsRoot.getChildFile("drums");
        struct DrumFile { const char* fileName; int rootKey; };
        const DrumFile drumFiles[] = {
            { "KICK_AC.wav", 36 },
            { "SNARE_LIVE.wav", 38 },
            { "HAT2.wav", 42 },
            { "SPLASH10.wav", 55 },
            { "CRASH18.wav", 49 }
        };
        auto& regions = backingSampleRegions[2];
        auto& keyMap = backingSampleMap[2];
        for (const auto& drum : drumFiles)
        {
            const auto sampleFile = drumsDirectory.getChildFile(drum.fileName);
            if (!sampleFile.existsAsFile())
            {
                DBG("BACKING DRUMS: missing " + sampleFile.getFullPathName());
                continue;
            }
            std::unique_ptr<juce::AudioFormatReader> reader(audioFormatManager.createReaderFor(sampleFile));
            if (reader == nullptr || reader->lengthInSamples < 2 || reader->lengthInSamples > 12000000)
            {
                DBG("BACKING DRUMS: cannot read " + sampleFile.getFileName());
                continue;
            }
            BackingSampleRegion region;
            region.sourceSampleRate = reader->sampleRate;
            region.rootKey = drum.rootKey;
            region.lowKey = drum.rootKey;
            region.highKey = drum.rootKey;
            region.looping = false;
            const int channels = juce::jlimit(1, 2, static_cast<int>(reader->numChannels));
            region.audio.setSize(channels, static_cast<int>(reader->lengthInSamples));
            reader->read(&region.audio, 0, static_cast<int>(reader->lengthInSamples), 0, true, true);
            const int regionIndex = static_cast<int>(regions.size());
            regions.push_back(std::move(region));
            keyMap[static_cast<size_t>(drum.rootKey)] = regionIndex;
            DBG("BACKING DRUMS: loaded " + sampleFile.getFileName()
                + ", frames=" + juce::String(static_cast<int>(reader->lengthInSamples)));
        }

        // Route common General MIDI percussion notes to the nearest matching
        // acoustic drum sample while keeping every sample at its original pitch.
        const auto assign = [&keyMap](int midi, int sampleKey)
        {
            const int index = keyMap[static_cast<size_t>(sampleKey)];
            if (index >= 0) keyMap[static_cast<size_t>(midi)] = index;
        };
        assign(35, 36); assign(36, 36);                 // kick
        assign(37, 38); assign(38, 38); assign(40, 38); // snare / rim-ish hits
        assign(42, 42); assign(44, 42);                 // closed/pedal hi-hat
        assign(46, 42);                                 // open hi-hat fallback
        assign(49, 49); assign(57, 49);                 // crash
        assign(52, 49);                                 // Chinese cymbal -> crash
        assign(55, 55);                                 // splash
        assign(51, 49);                                 // ride -> crash fallback

        const bool ready = std::any_of(keyMap.begin(), keyMap.end(), [](int i) { return i >= 0; });
        backingSamplesLoaded[2].store(ready, std::memory_order_release);
        DBG("BACKING DRUMS: " + juce::String(static_cast<int>(regions.size()))
            + " WAV samples " + (ready ? "READY" : "FAILED"));
    }

    DBG("BACKING SFZ BANKS: bass and piano only; drums use the server WAV kit");
    struct BankSpec { int instrument; juce::File sfz; };
    const BankSpec banks[] = {
        { 1, assetsRoot.getChildFile("bass").getChildFile("FingerBassYR 20190930.sfz") },
        { 3, assetsRoot.getChildFile("piano").getChildFile("UprightPianoKW-small-20190703.sfz") }
    };

    for (const auto& bank : banks)
    {
        const auto& sfz = bank.sfz;
        if (! sfz.existsAsFile())
        {
            DBG("BACKING SFZ: missing " + sfz.getFileName() + "; using procedural fallback for instrument " + juce::String(bank.instrument));
            continue;
        }

        struct Pending { juce::String sample; int root=60, low=0, high=127; double loopStart=-1, loopEnd=-1; bool looping=false; };
        std::vector<Pending> pending;
        Pending current;
        bool inRegion = false;
        juce::String defaultPath;
        bool groupLooping = false;
        auto flush = [&]() { if (inRegion && current.sample.isNotEmpty()) pending.push_back(current); current = Pending{}; inRegion = false; };
        auto applyOpcode = [&](const juce::String& key, juce::String value)
        {
            value = value.unquoted();
            if (key == "default_path") defaultPath = value;
            else if (key == "loop_mode")
            {
                groupLooping = (value == "loop_continuous" || value == "loop_sustain");
                if (inRegion) current.looping = groupLooping;
            }
            else if (inRegion)
            {
                if (key == "sample") current.sample = value;
                else if (key == "pitch_keycenter") { int k = midiKey(value); if (k >= 0) current.root = k; }
                else if (key == "key")
                {
                    // In SFZ, key=K means this region is valid only for K.
                    // Setting only the root key made every Steel Drum region
                    // match every MIDI note, so the first sample was reused.
                    int k = midiKey(value);
                    if (k >= 0) { current.root = k; current.low = k; current.high = k; }
                }
                else if (key == "lokey") { int k = midiKey(value); if (k >= 0) current.low = k; }
                else if (key == "hikey") { int k = midiKey(value); if (k >= 0) current.high = k; }
                else if (key == "loop_start") current.loopStart = value.getDoubleValue();
                else if (key == "loop_end") current.loopEnd = value.getDoubleValue();
            }
        };

        const auto lines = juce::StringArray::fromLines(sfz.loadFileAsString());
        for (auto line : lines)
        {
            line = line.trim();
            if (line.isEmpty() || line.startsWith("//")) continue;
            // Tokenize tags and key=value opcodes; supports both multiline FreePats
            // SFZ and inline region declarations used by the Steel Drum bank.
            juce::StringArray tokens;
            juce::String token;
            bool quoted = false;
            for (int i=0; i<line.length(); ++i)
            {
                auto ch = line[i];
                if (ch == '"') quoted = !quoted;
                if (juce::CharacterFunctions::isWhitespace(ch) && !quoted) { if (token.isNotEmpty()) { tokens.add(token); token.clear(); } }
                else token += ch;
            }
            if (token.isNotEmpty()) tokens.add(token);
            for (auto item : tokens)
            {
                if (item.startsWithIgnoreCase("<region>")) { flush(); inRegion = true; current.looping = groupLooping; item = item.substring(8); if (item.isEmpty()) continue; }
                else if (item.startsWithIgnoreCase("<group>")) { flush(); item = item.substring(7); if (item.isEmpty()) continue; }
                else if (item.startsWithIgnoreCase("<global>") || item.startsWithIgnoreCase("<control>") || item.startsWithIgnoreCase("<master>")) { flush(); auto pos=item.indexOf(">"); item = pos >= 0 ? item.substring(pos+1) : juce::String{}; if (item.isEmpty()) continue; }
                const int eq = item.indexOfChar('=');
                if (eq > 0) applyOpcode(item.substring(0,eq), item.substring(eq+1));
            }
        }
        flush();

        auto& regions = backingSampleRegions[static_cast<size_t>(bank.instrument)];
        for (const auto& src : pending)
        {
            auto relative = src.sample.replaceCharacter('\\', '/');
            auto sampleFile = sfz.getParentDirectory().getChildFile(defaultPath + relative);
            if (!sampleFile.existsAsFile()) sampleFile = sfz.getParentDirectory().getChildFile(relative);
            if (!sampleFile.existsAsFile()) { DBG("BACKING SFZ: missing sample " + sampleFile.getFullPathName()); continue; }
            std::unique_ptr<juce::AudioFormatReader> reader(audioFormatManager.createReaderFor(sampleFile));
            if (reader == nullptr || reader->lengthInSamples < 2 || reader->lengthInSamples > 12000000) continue;
            BackingSampleRegion region;
            region.sourceSampleRate = reader->sampleRate;
            region.rootKey = juce::jlimit(0,127,src.root);
            region.lowKey = juce::jlimit(0,127,src.low);
            region.highKey = juce::jlimit(region.lowKey,127,src.high);
            region.loopStart = src.loopStart; region.loopEnd = src.loopEnd;
            region.looping = src.looping && src.loopStart >= 0 && src.loopEnd > src.loopStart;
            const int channels = juce::jlimit(1,2,static_cast<int>(reader->numChannels));
            region.audio.setSize(channels, static_cast<int>(reader->lengthInSamples));
            reader->read(&region.audio, 0, static_cast<int>(reader->lengthInSamples), 0, true, true);
            regions.push_back(std::move(region));
        }
        for (int midi=0; midi<128; ++midi)
        {
            int best=-1, distance=1000;
            for (size_t i=0; i<regions.size(); ++i)
            {
                const auto& r=regions[i];
                if (midi < r.lowKey || midi > r.highKey) continue;
                const int d=std::abs(midi-r.rootKey);
                if (d < distance) { best=static_cast<int>(i); distance=d; }
            }
            backingSampleMap[static_cast<size_t>(bank.instrument)][static_cast<size_t>(midi)] = best;
        }
        const bool ready = !regions.empty() && std::any_of(backingSampleMap[static_cast<size_t>(bank.instrument)].begin(), backingSampleMap[static_cast<size_t>(bank.instrument)].end(), [](int i){ return i>=0; });
        backingSamplesLoaded[static_cast<size_t>(bank.instrument)].store(ready, std::memory_order_release);
        DBG("BACKING SFZ: instrument=" + juce::String(bank.instrument) + ", regions=" + juce::String(static_cast<int>(regions.size())) + ", file=" + sfz.getFileName() + (ready ? " READY" : " FAILED"));
    }
}

void MainComponent::loadMetronomeSamples(const juce::File& assetsRoot)
{
    // Called only while the audio device is stopped: no allocation or file I/O
    // happens in prepareToPlay()/getNextAudioBlock().
    metronomeAccentBuffer.setSize(0, 0);
    metronomeNormalBuffer.setSize(0, 0);
    metronomeSamplesRemaining = 0;
    metronomePlaybackPosition = 0;

    if (! assetsRoot.isDirectory())
        return;

    auto loadClick = [this](const juce::File& file, juce::AudioBuffer<float>& buffer)
    {
        if (! file.existsAsFile())
        {
            DBG("METRONOME: missing " + file.getFullPathName());
            return;
        }

        std::unique_ptr<juce::AudioFormatReader> reader(
            audioFormatManager.createReaderFor(file));

        if (reader == nullptr || reader->lengthInSamples <= 0)
        {
            DBG("METRONOME: cannot read " + file.getFileName());
            return;
        }

        const int channels = juce::jlimit(
            1, 2, static_cast<int>(reader->numChannels));
        const int samples = static_cast<int>(reader->lengthInSamples);
        buffer.setSize(channels, samples);
        reader->read(&buffer, 0, samples, 0, true, true);
    };

    const auto metronomeDirectory = assetsRoot.getChildFile("metronome");
    loadClick(metronomeDirectory.getChildFile("wooden-metronome-click.wav"),
              metronomeAccentBuffer);
    loadClick(metronomeDirectory.getChildFile("light-clicking-perc.wav"),
              metronomeNormalBuffer);
}

float MainComponent::renderBackingSample(int instrument, int midiNote, double elapsedOutputSamples, double outputSampleRate) const
{
    if (instrument < 1 || instrument > 3 || midiNote < 0 || midiNote > 127 || outputSampleRate <= 0.0
        || !backingSamplesLoaded[static_cast<size_t>(instrument)].load(std::memory_order_acquire)) return 0.0f;
    // The drum lane uses dedicated one-shot WAVs. Keep their recorded pitch.
    int playedMidi = midiNote;
    if (instrument == 2)
    {
        switch (midiNote)
        {
            case 35: case 36: playedMidi = 36; break; // kick
            case 37: case 38: case 40: playedMidi = 38; break; // snare
            case 42: case 44: case 46: playedMidi = 42; break; // hi-hat
            case 49: case 51: case 52: case 57: playedMidi = 49; break; // cymbal
            case 55: playedMidi = 55; break; // splash
            default: playedMidi = 38; break;
        }
    }
    const auto index = backingSampleMap[static_cast<size_t>(instrument)][static_cast<size_t>(playedMidi)];
    const auto& regions = backingSampleRegions[static_cast<size_t>(instrument)];
    if (index < 0 || index >= static_cast<int>(regions.size())) return 0.0f;
    const auto& region = regions[static_cast<size_t>(index)];
    const int total = region.audio.getNumSamples();
    if (total < 2) return 0.0f;
    const double ratio = std::pow(2.0, static_cast<double>(playedMidi-region.rootKey)/12.0);
    double pos = elapsedOutputSamples / outputSampleRate * region.sourceSampleRate * ratio;
    if (region.looping && region.loopEnd > region.loopStart && pos >= region.loopEnd)
        pos = region.loopStart + std::fmod(pos-region.loopStart, region.loopEnd-region.loopStart);
    else if (pos >= total-1) return 0.0f;
    int i0=juce::jlimit(0,total-1,static_cast<int>(pos));
    int i1=i0+1;
    if (region.looping && i1 >= static_cast<int>(region.loopEnd)) i1=juce::jlimit(0,total-1,static_cast<int>(region.loopStart));
    else i1=juce::jmin(i1,total-1);
    const float frac=static_cast<float>(pos-i0);
    float a=0,b=0;
    for (int ch=0; ch<region.audio.getNumChannels(); ++ch) { a+=region.audio.getSample(ch,i0); b+=region.audio.getSample(ch,i1); }
    return (a+(b-a)*frac)/static_cast<float>(juce::jmax(1,region.audio.getNumChannels()));
}

float MainComponent::renderGuitarSample(int midiNote, double elapsedOutputSamples,
                                        double outputSampleRate,
                                        double pitchOffsetSemitones) const
{
    if (!guitarSamplesLoaded.load(std::memory_order_acquire)
        || midiNote < 0 || midiNote >= 128 || outputSampleRate <= 0.0)
        return 0.0f;

    const int regionIndex = guitarRegionForMidi[static_cast<size_t>(midiNote)];
    if (regionIndex < 0 || regionIndex >= static_cast<int>(guitarSampleRegions.size()))
        return 0.0f;

    const auto& region = guitarSampleRegions[static_cast<size_t>(regionIndex)];
    const int totalSamples = region.audio.getNumSamples();
    if (totalSamples < 2)
        return 0.0f;

    // A bend offsets the pitch continuously; the region is still chosen for the
    // written note, so only the playback rate changes.
    const double pitchRatio = std::pow(
        2.0,
        (static_cast<double>(midiNote - region.rootKey) + pitchOffsetSemitones) / 12.0);
    double sourcePosition = (elapsedOutputSamples / outputSampleRate) * region.sourceSampleRate * pitchRatio;

    if (region.looping && region.loopEnd > region.loopStart && sourcePosition >= region.loopEnd)
        sourcePosition = region.loopStart + std::fmod(sourcePosition - region.loopStart,
                                                      region.loopEnd - region.loopStart);
    else if (sourcePosition >= static_cast<double>(totalSamples - 1))
        return 0.0f;

    if (region.looping && sourcePosition >= region.loopEnd)
        sourcePosition = region.loopStart;

    const int index0 = juce::jlimit(0, totalSamples - 1, static_cast<int>(sourcePosition));
    int index1 = index0 + 1;
    if (region.looping && index1 >= static_cast<int>(region.loopEnd))
        index1 = juce::jlimit(0, totalSamples - 1, static_cast<int>(region.loopStart));
    else
        index1 = juce::jmin(index1, totalSamples - 1);

    const float fraction = static_cast<float>(sourcePosition - static_cast<double>(index0));
    float sample0 = 0.0f;
    float sample1 = 0.0f;
    const int channels = region.audio.getNumChannels();
    for (int channel = 0; channel < channels; ++channel)
    {
        sample0 += region.audio.getSample(channel, index0);
        sample1 += region.audio.getSample(channel, index1);
    }
    const float divisor = 1.0f / static_cast<float>(juce::jmax(1, channels));
    return (sample0 + (sample1 - sample0) * fraction) * divisor;
}

static juce::AudioBuffer<float> makePitchPreservingTimeStretch(
    const juce::AudioBuffer<float>& source, double speedRatio)
{
    const int sourceLength = source.getNumSamples();
    const int channels = source.getNumChannels();
    constexpr int frameSize = 2048;
    if (sourceLength <= 0 || channels <= 0)
        return {};
    if (sourceLength <= frameSize || std::abs(speedRatio - 1.0) < 0.001)
        return juce::AudioBuffer<float>(source);

    speedRatio = juce::jlimit(0.5, 1.2, speedRatio);
    constexpr int overlap = frameSize / 2;
    constexpr int synthesisHop = frameSize - overlap;
    constexpr int searchRadius = 256;
    const int outputLength = juce::jmax(frameSize,
        static_cast<int>(std::ceil(static_cast<double>(sourceLength) / speedRatio)));

    juce::AudioBuffer<float> output(channels, outputLength);
    output.clear();
    juce::AudioBuffer<float> weights(1, outputLength);
    weights.clear();

    int previousSourceStart = 0;
    bool firstFrame = true;
    for (int outputStart = 0; outputStart < outputLength; outputStart += synthesisHop)
    {
        int candidate = firstFrame ? 0 : static_cast<int>(std::llround(outputStart * speedRatio));
        if (!firstFrame)
        {
            const int expected = candidate;
            const int minCandidate = juce::jmax(0, expected - searchRadius);
            const int maxCandidate = juce::jmin(sourceLength - frameSize, expected + searchRadius);
            double bestCorrelation = -1.0e30;
            int bestCandidate = juce::jlimit(0, juce::jmax(0, sourceLength - frameSize), expected);
            const int compareCount = juce::jmin(overlap, juce::jmin(outputLength - outputStart, sourceLength));
            for (int test = minCandidate; test <= maxCandidate; test += 8)
            {
                double dot = 0.0, energyA = 1.0e-12, energyB = 1.0e-12;
                const int available = juce::jmin(compareCount, juce::jmin(sourceLength - test,
                    sourceLength - juce::jmin(sourceLength - 1, previousSourceStart + synthesisHop)));
                for (int i = 0; i < available; i += 4)
                {
                    const float a = source.getSample(0, test + i);
                    const int previousIndex = previousSourceStart + synthesisHop + i;
                    if (previousIndex >= sourceLength) break;
                    const float b = source.getSample(0, previousIndex);
                    dot += static_cast<double>(a) * b;
                    energyA += static_cast<double>(a) * a;
                    energyB += static_cast<double>(b) * b;
                }
                const double corr = dot / std::sqrt(energyA * energyB);
                if (corr > bestCorrelation) { bestCorrelation = corr; bestCandidate = test; }
            }
            candidate = bestCandidate;
        }

        if (candidate >= sourceLength) break;
        const int count = juce::jmin(frameSize, juce::jmin(outputLength - outputStart, sourceLength - candidate));
        if (count <= 0) break;
        for (int i = 0; i < count; ++i)
        {
            const int outIndex = outputStart + i;
            const float fadeIn = firstFrame || i >= overlap ? 1.0f
                : static_cast<float>(i) / static_cast<float>(juce::jmax(1, overlap - 1));
            const float fadeOut = (!firstFrame && i < overlap) ? 1.0f - fadeIn : 0.0f;
            for (int ch = 0; ch < channels; ++ch)
            {
                const float newSample = source.getSample(ch, candidate + i);
                if (firstFrame || i >= overlap)
                    output.addSample(ch, outIndex, newSample);
                else
                {
                    // The previous frame already occupies this overlap; crossfade it.
                    const float oldSample = output.getSample(ch, outIndex);
                    output.setSample(ch, outIndex, oldSample * fadeOut + newSample * fadeIn);
                }
            }
        }
        previousSourceStart = candidate;
        firstFrame = false;
    }

    // Clear any unused tail if the source was shorter than one frame.
    return output;
}

bool MainComponent::loadExternalAudioTrack(size_t index, const juce::File& file,
                                          bool normaliseInstrumentalPeak)
{
    if (index >= externalAudioTracks.size())
        return false;

    if (!file.existsAsFile())
    {
        appendAudioDebugLog("STEM[" + juce::String(index)
                            + "] MISSING " + file.getFullPathName());
        DBG("External audio track not found: " + file.getFullPathName());
        return false;
    }

    std::unique_ptr<juce::AudioFormatReader> reader(audioFormatManager.createReaderFor(file));
    if (reader == nullptr || reader->lengthInSamples <= 0 || reader->numChannels <= 0)
    {
        appendAudioDebugLog("STEM[" + juce::String(index)
                            + "] DECODE FAILED " + file.getFileName()
                            + " bytes=" + juce::String(file.getSize()));
        DBG("Could not decode external audio track: " + file.getFullPathName());
        return false;
    }

    auto& track = externalAudioTracks[index];
    const int channels = static_cast<int>(juce::jmin<uint32_t>(2, reader->numChannels));

    appendAudioDebugLog("STEM[" + juce::String(index) + "] "
                        + file.getFileName()
                        + " bytes=" + juce::String(file.getSize())
                        + " len=" + juce::String(reader->lengthInSamples)
                        + " rate=" + juce::String(reader->sampleRate)
                        + " ch=" + juce::String(reader->numChannels));

    // The server's MP3 stems are raw CBR streams without a gapless
    // (Xing/LAME) header. JUCE's MP3 decoder therefore leaves the standard
    // MP3 priming in front of the audio: 1105 samples of codec/encoder delay,
    // plus a full 1152-sample silent frame when the encoder wrote one.
    // Without trimming this, every stem starts ~51 ms after the MIDI and
    // metronome timeline. Detect the silent priming frame from the decoded
    // PCM instead of relying on the file name alone.
    int sourceStartOffset = 0;

    if (file.hasFileExtension("mp3"))
    {
        constexpr int probeFrameSamples = 1152;
        const int probeSamples = static_cast<int>(
            juce::jmin<int64_t>(
                reader->lengthInSamples,
                probeFrameSamples));

        juce::AudioBuffer<float> probe(channels, probeSamples);
        probe.clear();

        if (probeSamples > 0
            && reader->read(&probe, 0, probeSamples, 0, true, true))
        {
            float probeMagnitude = 0.0f;

            for (int channel = 0; channel < channels; ++channel)
            {
                probeMagnitude = juce::jmax(
                    probeMagnitude,
                    probe.getMagnitude(channel, 0, probeSamples));
            }

            const bool firstFrameIsSilent =
                probeMagnitude < 1.0e-4f;

            // MP3 frames always decode to 1152 samples per channel and the
            // decoder delay is 1105 samples per channel, regardless of the
            // file's sample rate. Converting the 44.1 kHz durations to
            // seconds and back over-trimmed 48/96 kHz stems by ~9%.
            sourceStartOffset =
                1105 + (firstFrameIsSilent ? 1152 : 0);
        }
    }

    // Load the whole stem (minus the MP3 priming): the song plays to the end
    // of the MIDI, not to a fixed one-minute window.
    const int samples = static_cast<int>(juce::jmin<int64_t>(
        reader->lengthInSamples,
        static_cast<int64_t>(std::numeric_limits<int>::max())));

    const int samplesToRead =
        juce::jmax(0, samples - sourceStartOffset);

    track.audio.setSize(channels, samplesToRead);
    track.audio.clear();

    if (samplesToRead <= 0)
    {
        track.audio.setSize(0, 0);
        appendAudioDebugLog("STEM[" + juce::String(index) + "] READ FAILED read="
                            + juce::String(samplesToRead)
                            + " offset=" + juce::String(sourceStartOffset));
        DBG("Failed reading external audio track: " + file.getFullPathName());
        return false;
    }

    // JUCE estimates MP3 length from the compressed file size. Without a
    // gapless header that estimate can overshoot the real number of decoded
    // samples, and a single read of the whole file then fails at the tail.
    // Read in blocks and keep everything the decoder actually produced.
    int writtenSamples = 0;
    constexpr int chunkSize = 4096;

    while (writtenSamples < samplesToRead)
    {
        const int toRead = juce::jmin(chunkSize, samplesToRead - writtenSamples);

        if (! reader->read(&track.audio, writtenSamples, toRead,
                           sourceStartOffset + writtenSamples, true, true))
            break;

        writtenSamples += toRead;
    }

    if (writtenSamples <= 0)
    {
        track.audio.setSize(0, 0);
        appendAudioDebugLog("STEM[" + juce::String(index) + "] READ FAILED read="
                            + juce::String(samplesToRead)
                            + " offset=" + juce::String(sourceStartOffset));
        DBG("Failed reading external audio track: " + file.getFullPathName());
        return false;
    }

    if (writtenSamples < samplesToRead)
    {
        track.audio.setSize(channels, writtenSamples, true, false, false);

        appendAudioDebugLog("STEM[" + juce::String(index) + "] PARTIAL samples="
                            + juce::String(writtenSamples) + "/"
                            + juce::String(samplesToRead));
    }

    // Instrumental loudness: the single full-mix MP3 is usually mastered far
    // below the four separate stems, so at the same fader it sounded quiet.
    // Only this track is normalised (the stems keep their original levels):
    // a quiet file is boosted to ~0.95 peak, a loud one is never attenuated,
    // and the fader's extra headroom (up to 2.0) is what the player uses to go
    // louder. No compression or limiting is added to the audio callback.
    if (normaliseInstrumentalPeak)
    {
        float peak = 0.0f;

        for (int channel = 0; channel < channels; ++channel)
            peak = juce::jmax(peak,
                              track.audio.getMagnitude(channel, 0, writtenSamples));

        double sumSquares = 0.0;

        for (int channel = 0; channel < channels; ++channel)
        {
            const auto* data = track.audio.getReadPointer(channel);

            for (int sample = 0; sample < writtenSamples; ++sample)
                sumSquares += static_cast<double>(data[sample]) * data[sample];
        }

        const double rms = writtenSamples > 0 && channels > 0
            ? std::sqrt(sumSquares / (static_cast<double>(writtenSamples) * channels))
            : 0.0;

        constexpr float targetPeak = 0.95f;
        // +18 dB is the sanity cap: a file that is almost silent must not be
        // amplified into noise, and a broken/NaN measurement is ignored.
        constexpr float maxBoost = 8.0f;

        float appliedGain = 1.0f;

        if (std::isfinite(peak) && peak > 1.0e-6f && peak < targetPeak)
        {
            appliedGain = juce::jmin(targetPeak / peak, maxBoost);
            track.audio.applyGain(appliedGain);
        }

        appendAudioDebugLog(
            "INSTRUMENTAL peak=" + juce::String(peak, 4)
            + " rms=" + juce::String(rms, 4)
            + " gain=" + juce::String(appliedGain, 3)
            + " afterPeak=" + juce::String(
                  std::isfinite(peak) ? juce::jmin(1.0f, peak * appliedGain) : 0.0f, 4));
    }

    track.sourceSampleRate = reader->sampleRate;
    track.loaded.store(true, std::memory_order_release);
    appendAudioDebugLog("STEM[" + juce::String(index) + "] OK samples="
                        + juce::String(writtenSamples));
    DBG("Loaded external audio track: " + file.getFullPathName()
        + " (" + juce::String(samplesToRead) + " samples, "
        + juce::String(reader->sampleRate) + " Hz, "
        + juce::String(static_cast<double>(samplesToRead) / reader->sampleRate, 2)
        + " seconds; full stem; trimmed "
        + juce::String(sourceStartOffset) + " MP3 priming samples)");
    return true;
}

void MainComponent::prepareToPlay(
    int samplesPerBlockExpected,
    double sampleRate)
{
    juce::ignoreUnused(
        samplesPerBlockExpected);

    // The audio callback receives one buffer channel per active input. Cache
    // that count and the active-index -> hardware-channel map so guitar capture
    // can select any active input without querying the device from the
    // realtime thread.
    cachedSampleRate.store(sampleRate, std::memory_order_relaxed);
    refreshDeviceLatency();
    uiSounds.prepare(sampleRate);

    if (voiceChat != nullptr)
        voiceChat->prepare(sampleRate);
    previewPlayer.setOutputSampleRate(sampleRate);
    backgroundPlayer.setOutputSampleRate(sampleRate);
    activeInputChannels.store(0, std::memory_order_relaxed);
    activeInputHardwareChannels.fill(-1);

    // -1 makes the first audio block choose the loudest active input instead
    // of always starting on hardware channel 1.
    currentInputChannel = -1;

    if (auto* device = deviceManager.getCurrentAudioDevice())
    {
        const auto names = device->getInputChannelNames();
        const auto active = device->getActiveInputChannels();
        const int maxActive = static_cast<int>(activeInputHardwareChannels.size());
        const int hardwareCount = juce::jmin(names.size(), maxActive);
        int activeIndex = 0;

        for (int hardware = 0;
            hardware < hardwareCount;
            ++hardware)
        {
            if (!active[hardware])
                continue;

            activeInputHardwareChannels[static_cast<size_t>(activeIndex)] = hardware;
            ++activeIndex;
        }

        activeInputChannels.store(activeIndex, std::memory_order_relaxed);
    }


    // Audio formats were registered in the constructor before the sample bank
    // was loaded.  Metronome clicks are decoded by loadMetronomeSamples() while
    // the device is stopped; prepareToPlay() must not touch the filesystem.

    //==========================================================================
    // Pitch buffers

    // ~93 ms of signal at any device rate: the detector and the onset
    // threshold behave the same at 44.1, 48, 88.2 and 96 kHz. The buffers are
    // allocated at the maximum size so a device change never frees memory the
    // analysis thread may still be reading.
    const int analysisWindow = juce::jlimit (
        1024, maxPitchAnalysisSize,
        static_cast<int> (std::lround (sampleRate * 0.093)));

    pitchAnalysisWindow.store (analysisWindow, std::memory_order_relaxed);

    pitchBuffer.setSize (1, maxPitchAnalysisSize, false, true, true);

    pitchBuffer.clear();

    pitchAnalysisBuffer.setSize (1, maxPitchAnalysisSize, false, true, true);

    pitchAnalysisBuffer.clear();

    pitchAnalysisBuffer2.setSize (1, maxPitchAnalysisSize, false, true, true);

    pitchAnalysisBuffer2.clear();

    pitchBufferPosition = 0;

    pitchBufferReady.store(
        false,
        std::memory_order_relaxed);

    pitchBufferReady2.store(
        false,
        std::memory_order_relaxed);

    //==========================================================================
 // Metronome timing

    metronome.setSampleRate(
        sampleRate);

    metronome.setBpm(
        bpm.load(
            std::memory_order_relaxed));

    metronome.resetScheduler(
        0);

    //==========================================================================
    // Audio timeline

    audioSampleCounter.store(
        0,
        std::memory_order_relaxed);

    // A gate belongs to the previous timeline: the device may restart with a
    // different sample rate or buffer size, so any scheduled stop is stale.
    practiceGateArmed.store(
        false,
        std::memory_order_relaxed);

    practiceGateSample.store(
        0,
        std::memory_order_relaxed);

}

void MainComponent::getNextAudioBlock(
    const juce::AudioSourceChannelInfo& bufferToFill)
{
    if (bufferToFill.buffer == nullptr)
        return;

    //==========================================================================
    // Sample counter

    const auto currentSample =
        audioSampleCounter.load(
            std::memory_order_relaxed);

    audioSampleCounter.fetch_add(
        static_cast<uint64_t>(
            bufferToFill.numSamples),
        std::memory_order_relaxed);

    //==========================================================================
    // Practice gate
    //
    // The message thread schedules the exact sample at which the musical
    // timeline must stop. Only the musical layers are shortened; input
    // capture, pitch analysis and guitar monitoring keep the full block.

    const bool practiceHeld =
        practiceHoldActive.load(std::memory_order_acquire);

    int musicSamples = bufferToFill.numSamples;
    bool practiceGateReached = false;
    uint64_t practiceGateValue = 0;

    if (! practiceHeld
        && gameState == GameState::Playing
        && practiceActive.load(std::memory_order_relaxed)
        && practiceGateArmed.load(std::memory_order_acquire))
    {
        practiceGateValue =
            practiceGateSample.load(std::memory_order_relaxed);

        const auto blockEnd =
            currentSample + static_cast<uint64_t>(bufferToFill.numSamples);

        // A zero gate means the message thread disarmed it between the two
        // loads above (pause, release, menu). Never treat it as sample zero:
        // that would freeze the whole timeline at the wrong position.
        if (practiceGateValue != 0
            && practiceGateValue <= blockEnd)
        {
            practiceGateReached = true;
            musicSamples = practiceGateValue > currentSample
                ? static_cast<int>(practiceGateValue - currentSample)
                : 0;
        }
    }

    //==========================================================================
// Beat scheduler

    int metronomeTriggerOffset = -1;

    if (gameState == GameState::Playing && ! practiceHeld)
    {
        metronomeTriggerOffset = metronome.processScheduler(
            currentSample,
            musicSamples);
    }

    //==========================================================================
    // Playhead

    if (gameState == GameState::Playing && ! practiceHeld)
    {
        const auto currentGameplayStart =
            gameplayStartSample.load(
                std::memory_order_relaxed);

        if (currentSample >= currentGameplayStart)
        {
            // Beat position follows the tempo anchor, so it stays continuous
            // when the player changes BPM mid-song.
            currentPlayheadBeat.store(
                getSongBeatForSample(currentSample),
                std::memory_order_relaxed);

            // The UI scrolls to the beat the player hears, not to the block
            // being rendered: with a 2048/4096-sample buffer the two differ
            // by tens of milliseconds, which is visible on the note highway.
            const double outputLatencyMs =
                deviceOutputLatencyMs.load(std::memory_order_relaxed);
            const double rate =
                cachedSampleRate.load(std::memory_order_relaxed);
            const auto displayLatencySamples = static_cast<uint64_t>(
                std::llround(juce::jlimit(0.0, 500.0, outputLatencyMs)
                             * rate / 1000.0));
            const auto audibleSample = juce::jmax(
                currentGameplayStart,
                currentSample > displayLatencySamples
                    ? currentSample - displayLatencySamples
                    : 0);

            audiblePlayheadBeat.store(
                getSongBeatForSample(audibleSample),
                std::memory_order_relaxed);
        }
    }

    //==========================================================================
    // Input samples
    //
    // IMPORTANT:
    // Use startSample because AudioSourceChannelInfo can point to an
    // offset inside the AudioBuffer.
    //
    // JUCE fills channels 0..outputCount-1 with the output buffers (including
    // the first inputs) and appends input-only channels when the device has
    // more inputs than outputs. Never assume the guitar is on channel 0: the
    // user may have it on any input of a multi-channel interface.

    const int inputChannelCount = juce::jlimit(
        0,
        bufferToFill.buffer->getNumChannels(),
        activeInputChannels.load(std::memory_order_relaxed));

    const int outputChannelCount = juce::jmin(
        2,
        bufferToFill.buffer->getNumChannels());

    int inputChannel = 0;

    if (inputChannelCount > 0)
    {
        const int requestedHardware =
            preferredInputChannel.load(std::memory_order_relaxed);

        int requestedIndex = -1;

        if (requestedHardware >= 0)
        {
            const int mappedCount = juce::jmin(
                inputChannelCount,
                static_cast<int>(activeInputHardwareChannels.size()));

            for (int index = 0; index < mappedCount; ++index)
            {
                if (activeInputHardwareChannels[static_cast<size_t>(index)]
                    == requestedHardware)
                {
                    requestedIndex = index;
                    break;
                }
            }
        }

        if (requestedIndex >= 0)
        {
            inputChannel = requestedIndex;
            currentInputChannel = requestedIndex;
        }
        else
        {
            // Auto mode: follow the loudest active input. On the first block,
            // or while the current input is silent, switch to the strongest
            // input immediately. Once a channel is producing signal, require
            // a clear advantage before switching to avoid flapping between
            // noisy inputs during a performance.
            const int previousChannel = currentInputChannel;
            int bestChannel = -1;
            float bestRms = 0.0f;

            for (int channel = 0;
                channel < inputChannelCount;
                ++channel)
            {
                const float rms = bufferToFill.buffer->getRMSLevel(
                    channel,
                    bufferToFill.startSample,
                    bufferToFill.numSamples);

                if (rms > bestRms)
                {
                    bestRms = rms;
                    bestChannel = channel;
                }
            }

            if (bestChannel < 0)
                bestChannel = 0;

            const bool previousValid =
                previousChannel >= 0
                && previousChannel < inputChannelCount;

            if (! previousValid)
            {
                inputChannel = bestChannel;
            }
            else
            {
                const float previousRms =
                    bufferToFill.buffer->getRMSLevel(
                        previousChannel,
                        bufferToFill.startSample,
                        bufferToFill.numSamples);

                // Match the pitch detector's silence threshold: a channel
                // below this level cannot produce a usable note.
                constexpr float silenceThreshold = 0.0020f;

                const bool previousIsSilent =
                    previousRms < silenceThreshold;

                if (previousIsSilent
                    && bestChannel != previousChannel
                    && bestRms > silenceThreshold)
                {
                    inputChannel = bestChannel;
                }
                else if (bestRms > previousRms * 1.6f + 0.0015f)
                {
                    inputChannel = bestChannel;
                }
                else
                {
                    inputChannel = previousChannel;
                }
            }

            currentInputChannel = inputChannel;
        }
    }

    const auto* samples = inputChannelCount > 0
        ? bufferToFill.buffer->getReadPointer(
              inputChannel,
              bufferToFill.startSample)
        : nullptr;

    // Voice chat captures the microphone channel selected in Settings from
    // the current audio device. -1 means "same channel as the guitar".
    if (voiceChat != nullptr && inputChannelCount > 0 && inputChannel >= 0)
    {
        int micIndex = inputChannel;
        const int micHardware =
            preferredMicChannel.load (std::memory_order_relaxed);

        if (micHardware >= 0)
        {
            const int mappedCount = juce::jmin (
                inputChannelCount,
                static_cast<int> (activeInputHardwareChannels.size()));

            for (int index = 0; index < mappedCount; ++index)
            {
                if (activeInputHardwareChannels[static_cast<size_t> (index)]
                    == micHardware)
                {
                    micIndex = index;
                    break;
                }
            }
        }

        if (micIndex >= 0 && micIndex < inputChannelCount)
        {
            const auto* micSamples = bufferToFill.buffer->getReadPointer (
                micIndex, bufferToFill.startSample);

            voiceChat->captureFromDeviceChannel (
                micSamples,
                bufferToFill.numSamples,
                cachedSampleRate.load (std::memory_order_relaxed));
        }
    }

    //==========================================================================
    // Input level metering
    //
    // Realtime-safe: plain arithmetic over the current block plus relaxed
    // atomic stores. The message thread reads these values at 30 Hz, applies
    // smoothing and paints the meter; nothing is allocated or locked here.

    if (samples != nullptr && bufferToFill.numSamples > 0)
    {
        double sum = 0.0;
        float peak = 0.0f;

        for (int i = 0; i < bufferToFill.numSamples; ++i)
        {
            const float value = samples[i];
            sum += static_cast<double>(value) * value;
            peak = juce::jmax(peak, std::abs(value));
        }

        const float rms = static_cast<float>(
            std::sqrt(sum / static_cast<double>(bufferToFill.numSamples)));

        inputMeterRms.store(rms, std::memory_order_relaxed);
        inputMeterPeak.store(peak, std::memory_order_relaxed);

        // A sample at or above full scale is the only clipping the client can
        // prove: an analogue overload of the interface is not observable here.
        if (peak >= 0.999f)
            inputClipEvents.fetch_add(1, std::memory_order_relaxed);

        const int mappedCount = juce::jmin(
            inputChannelCount,
            static_cast<int>(activeInputHardwareChannels.size()));

        inputMeterHardwareChannel.store(
            inputChannel < mappedCount
                ? activeInputHardwareChannels[static_cast<size_t>(inputChannel)]
                : -1,
            std::memory_order_relaxed);
    }
    else
    {
        inputMeterRms.store(0.0f, std::memory_order_relaxed);
        inputMeterPeak.store(0.0f, std::memory_order_relaxed);
        inputMeterHardwareChannel.store(-1, std::memory_order_relaxed);
    }

    //==========================================================================
    // Mono guitar -> stereo monitoring

    if (outputChannelCount > 0)
    {
        if (samples != nullptr)
        {
            auto* left = bufferToFill.buffer->getWritePointer(
                0,
                bufferToFill.startSample);

            for (int i = 0;
                i < bufferToFill.numSamples;
                ++i)
            {
                left[i] = samples[i];
            }

            if (outputChannelCount > 1)
            {
                auto* right = bufferToFill.buffer->getWritePointer(
                    1,
                    bufferToFill.startSample);

                for (int i = 0;
                    i < bufferToFill.numSamples;
                    ++i)
                {
                    right[i] = samples[i];
                }
            }
        }
        else
        {
            for (int channel = 0;
                channel < outputChannelCount;
                ++channel)
            {
                bufferToFill.buffer->clear(
                    channel,
                    bufferToFill.startSample,
                    bufferToFill.numSamples);
            }
        }
    }

    //==========================================================================
    //==========================================================================
// Pitch buffer

    const int analysisSize =
        pitchAnalysisWindow.load(std::memory_order_relaxed);

    for (int i = 0;
        i < bufferToFill.numSamples;
        ++i)
    {
        pitchBuffer.setSample(
            0,
            pitchBufferPosition,
            samples != nullptr ? samples[i] : 0.0f);

        ++pitchBufferPosition;

        if (pitchBufferPosition >= analysisSize)
        {
            //==================================================================
            // First analysis buffer
            //
            // This buffer has priority because it is the scoring buffer.

            if (!pitchBufferReady.load(
                std::memory_order_acquire))
            {
                auto* destination =
                    pitchAnalysisBuffer.getWritePointer(0);

                const auto* source =
                    pitchBuffer.getReadPointer(0);

                for (int sample = 0;
                    sample < analysisSize;
                    ++sample)
                {
                    destination[sample] =
                        source[sample];
                }

                const auto analysisStartSample =
                    currentSample
                    + static_cast<uint64_t>(i + 1)
                    - static_cast<uint64_t>(analysisSize);

                pitchAnalysisStartSample.store(
                    analysisStartSample,
                    std::memory_order_relaxed);

                // IMPORTANT:
                // Publish the completed buffer only after all samples
                // and metadata have been written.

                pitchBufferReady.store(
                    true,
                    std::memory_order_release);
            }

            //==================================================================
            // Second analysis buffer
            //
            // Display only. It does not participate in scoring.

            else if (!pitchBufferReady2.load(
                std::memory_order_acquire))
            {
                auto* destination =
                    pitchAnalysisBuffer2.getWritePointer(0);

                const auto* source =
                    pitchBuffer.getReadPointer(0);

                for (int sample = 0;
                    sample < analysisSize;
                    ++sample)
                {
                    destination[sample] =
                        source[sample];
                }

                const auto analysisStartSample =
                    currentSample
                    + static_cast<uint64_t>(i + 1)
                    - static_cast<uint64_t>(analysisSize);

                pitchAnalysisStartSample2.store(
                    analysisStartSample,
                    std::memory_order_relaxed);

                pitchBufferReady2.store(
                    true,
                    std::memory_order_release);
            }

            pitchBufferPosition = 0;
        }
    }

    //==========================================================================
    // VST monitor insert
    //
    // The dry guitar has already been copied to the pitch-analysis buffers
    // above, so note detection and scoring stay clean. The plugin processes
    // only the monitored output copy; stems, backing and the metronome are
    // mixed in afterwards and never pass through it.
    //
    // Realtime safety: VstHost::processBlock only reads atomics and a
    // pre-prepared slot. No allocation, locks or I/O.

    vstHost.processBlock(*bufferToFill.buffer,
                         bufferToFill.startSample,
                         bufferToFill.numSamples,
                         outputChannelCount);

    //==========================================================================
    // Live guitar monitoring level
    //
    // The fader sits after the VST insert so the plugin always receives the
    // same dry input, and after the distortion stage below so DRIVE keeps its
    // character at any monitoring level. The monitor is muted while the
    // sign-in/registration screen is up (background music only there); once
    // the player is in the main menu it follows the mixer as before.
    //
    // Realtime safety: relaxed atomic loads and preallocated buffer
    // arithmetic; no allocation, locks or I/O.

    auto applyLiveGuitarGain = [this, &bufferToFill, outputChannelCount]()
    {
        const bool monitoring =
            liveGuitarEnabled.load(std::memory_order_relaxed)
            && guitarMonitoringAllowed.load(std::memory_order_relaxed);

        const float gain = monitoring
            ? liveGuitarVolume.load(std::memory_order_relaxed)
            : 0.0f;

        if (gain >= 0.9995f)
            return;

        for (int channel = 0; channel < outputChannelCount; ++channel)
        {
            bufferToFill.buffer->applyGain(channel,
                                           bufferToFill.startSample,
                                           bufferToFill.numSamples,
                                           gain);
        }
    };

    if (gameState != GameState::Playing)
        applyLiveGuitarGain();

    //==========================================================================
    // Start metronome

    int metronomeBlockOffset = 0;

    if (gameState == GameState::Playing
        && metronome.consumeTrigger()
        && metronomeTriggerOffset >= 0)
    {
        if (countInActive.load(std::memory_order_acquire))
        {
            const int remaining =
                countInRemaining.load(std::memory_order_relaxed);
            if (remaining > 0)
                countInRemaining.store(remaining - 1, std::memory_order_relaxed);
        }

        metronomePlayingAccent =
            metronome.isAccent();

        metronomePlaybackPosition = 0;

        const auto& buffer =
            metronomePlayingAccent
            ? metronomeAccentBuffer
            : metronomeNormalBuffer;

        metronomeSamplesRemaining =
            buffer.getNumSamples();

        // Start the click on the exact beat sample inside this block instead
        // of quantising it to the block start.
        metronomeBlockOffset = metronomeTriggerOffset;
    }

    //==========================================================================
    // Preview song / background music
    //
    // This must stay above the gameplay-only early return below: on the song
    // select screen the callback returns before the guitar monitoring block,
    // and music rendered after that return would never reach the output. The
    // message thread guarantees that at most one of the two is playing, and
    // that neither plays during a game round (updateMusicState()); the
    // callback only renders the already-selected source.

    if (previewPlayer.isPlaying())
    {
        previewPlayer.render(*bufferToFill.buffer, bufferToFill.startSample,
                             bufferToFill.numSamples);
    }
    else if (backgroundPlayer.isPlaying())
    {
        backgroundPlayer.render(*bufferToFill.buffer, bufferToFill.startSample,
                                bufferToFill.numSamples);
    }

    //==========================================================================
    // Voice chat and UI sounds
    //
    // These must be mixed in every state: lobby voice is used while the room
    // waits for the second player (GameState::SongSelect) and while the tuner
    // is open (GameState::Tuner), both of which return before the gameplay
    // mix below. During a round they are mixed last, after the distortion and
    // the stems, so the plugin/amp path cannot process or cancel them.

    auto renderVoiceAndUiSounds = [this, &bufferToFill, outputChannelCount]()
    {
        if (bufferToFill.buffer == nullptr)
            return;

        uiSounds.render (*bufferToFill.buffer,
                         bufferToFill.startSample,
                         bufferToFill.numSamples);

        if (voiceChat != nullptr)
            voiceChat->mixIntoOutput (*bufferToFill.buffer,
                                      bufferToFill.startSample,
                                      bufferToFill.numSamples,
                                      outputChannelCount,
                                      cachedSampleRate.load(
                                          std::memory_order_relaxed));
    };

    //==========================================================================
    // Stop before the gameplay mix outside a round. The monitored guitar and
    // menu music have already been rendered above.

    if (gameState != GameState::Playing)
    {
        renderVoiceAndUiSounds();
        return;
    }

    // Apply distortion to the monitored guitar signal only after the clean samples
    // have been copied to the pitch-analysis buffers, preserving fair scoring.
    if (distortionEnabled.load(std::memory_order_relaxed))
    {
        const float drive = distortionDrive.load(std::memory_order_relaxed);
        const float tone = distortionTone.load(std::memory_order_relaxed);
        const int channels = outputChannelCount;
        // Gain-compensated soft clipping: increasing DRIVE adds saturation without
        // the huge output jump of an uncompensated tanh(x * drive).
        const float compensation = 1.0f / juce::jmax(1.0f, std::sqrt(drive));
        for (int channel = 0; channel < channels; ++channel)
        {
            auto* output = bufferToFill.buffer->getWritePointer(channel, bufferToFill.startSample);
            float lowState = distortionFilterState[channel];
            // TONE moves between a darker low-pass sound and a brighter direct sound.
            const float lowPass = 0.015f + (1.0f - tone) * 0.30f;
            for (int i = 0; i < bufferToFill.numSamples; ++i)
            {
                const float clean = output[i];
                const float saturated = std::tanh(clean * drive) * compensation;
                lowState += lowPass * (saturated - lowState);
                output[i] = lowState * (1.0f - tone) + saturated * tone;
            }
            distortionFilterState[channel] = lowState;
        }
    }

    // The pedal always sees the same level; the mixer fader attenuates the
    // processed guitar only.
    applyLiveGuitarGain();

    //==========================================================================
    // External music mixer. All four instrumental stems share gameplayStartSample and remain aligned.
    //
    // Practice mode freezes the whole musical timeline: while the transport is
    // held, the stems must be silent together with the metronome, the MIDI
    // backing and the playhead. The audio callback stops the stems on the
    // exact gate sample, and releasePracticeTransport() shifts both anchors by
    // the frozen duration, so the stems resume on the same beat.
    if (gameState == GameState::Playing && ! practiceHeld)
    {
        const uint64_t songStart = gameplayStartSample.load(std::memory_order_relaxed);
        const double outputRate = cachedSampleRate.load(std::memory_order_relaxed);
        if (outputRate > 0.0 && currentSample + static_cast<uint64_t>(musicSamples) > songStart)
        {
            const std::array<float, 4> stemGains = {
                midiDrumsEnabled.load(std::memory_order_relaxed) ? midiDrumsVolume.load(std::memory_order_relaxed) : 0.0f,
                midiBassEnabled.load(std::memory_order_relaxed) ? midiBassVolume.load(std::memory_order_relaxed) : 0.0f,
                midiRhythmGuitarEnabled.load(std::memory_order_relaxed) ? midiRhythmGuitarVolume.load(std::memory_order_relaxed) : 0.0f,
                midiPianoEnabled.load(std::memory_order_relaxed) ? midiPianoVolume.load(std::memory_order_relaxed) : 0.0f
            };
            // Instrumental mode: the single full-mix MP3 lives in track 0 and
            // uses its own mute/volume pair; the other three tracks are always
            // silent, so a stale stem from a previous song cannot leak through.
            // Read-only atomics, no allocation or locking in this callback.
            const bool instrumentalMode =
                instrumentalBackingActive.load(std::memory_order_relaxed);
            const std::array<float, 4> gains = instrumentalMode
                ? std::array<float, 4>{
                    instrumentalMixerEnabled.load(std::memory_order_relaxed)
                        ? instrumentalMixerVolume.load(std::memory_order_relaxed)
                        : 0.0f,
                    0.0f,
                    0.0f,
                    0.0f
                }
                : stemGains;
            const int outputChannels = outputChannelCount;
            for (size_t trackIndex = 0; trackIndex < externalAudioTracks.size(); ++trackIndex)
            {
                const auto& track = externalAudioTracks[trackIndex];
                const float gain = gains[trackIndex];
                auto playbackAudio = std::atomic_load(&track.playbackAudio);
                if (!track.loaded.load(std::memory_order_acquire) || gain <= 0.0001f
                    || playbackAudio == nullptr || playbackAudio->getNumSamples() <= 0
                    || track.sourceSampleRate <= 0.0)
                    continue;

                for (int i = 0; i < musicSamples; ++i)
                {
                    const uint64_t absoluteSample = currentSample + static_cast<uint64_t>(i);
                    if (absoluteSample < songStart)
                        continue; // four-beat count-in; audio starts on the game timeline
                    // The stems are time-stretched for the selected tempo and
                    // addressed by song beat, so a tempo change keeps the
                    // current musical position instead of restarting.
                    const double songBeat = getSongBeatForSample(absoluteSample);
                    if (songBeat < 0.0)
                        continue;
                    const double tempoBpm = bpm.load(std::memory_order_relaxed);
                    if (tempoBpm <= 0.0)
                        break;

                    // Per-song lane offset: a recorded track can start later
                    // than the chart. It stays silent until its offset, then
                    // plays from the buffer start; the chart/tabs/scoring never
                    // shift with it.
                    const double trackOffsetBeats =
                        track.offsetBeats.load(std::memory_order_relaxed);
                    const double shiftedBeat = songBeat - trackOffsetBeats;
                    if (shiftedBeat < 0.0)
                        continue;

                    const double sourcePos = shiftedBeat
                        * track.sourceSampleRate * 60.0 / tempoBpm;
                    if (sourcePos >= static_cast<double>(playbackAudio->getNumSamples() - 1))
                        break;
                    const int index0 = static_cast<int>(sourcePos);
                    const int index1 = juce::jmin(index0 + 1, playbackAudio->getNumSamples() - 1);
                    const float fraction = static_cast<float>(sourcePos - index0);
                    for (int channel = 0; channel < outputChannels; ++channel)
                    {
                        const int sourceChannel = juce::jmin(channel, track.audio.getNumChannels() - 1);
                        const float a = playbackAudio->getSample(sourceChannel, index0);
                        const float b = playbackAudio->getSample(sourceChannel, index1);
                        bufferToFill.buffer->addSample(channel, bufferToFill.startSample + i,
                            (a + (b - a) * fraction) * gain);
                    }
                }
            }
        }
    }

    //==========================================================================
    // MIDI guitar backing track. The pitch-analysis buffers above contain only
    // the clean physical guitar input, so this generated sound cannot affect scoring.
    if (midiBackingEnabled.load(std::memory_order_relaxed)
        && ! practiceHeld)
    {
        const double currentBpm = bpm.load(std::memory_order_relaxed);
        const double sr = cachedSampleRate.load(std::memory_order_relaxed);
        const uint64_t songStart = gameplayStartSample.load(std::memory_order_relaxed);
        const float backingVolume = midiBackingVolume.load(std::memory_order_relaxed);
        const auto& notes = gameSession.getMidiNotes();
        if (sr > 0.0 && currentBpm > 0.0 && backingVolume > 0.0f
            && notes.size() > 0 && currentSample + static_cast<uint64_t>(musicSamples) > songStart)
        {
            const double samplesPerBeat = sr * 60.0 / currentBpm;
            const int channels = outputChannelCount;
            const int blockSamples = musicSamples;
            const double blockStart = static_cast<double>(currentSample);
            const double blockEnd = blockStart + static_cast<double>(blockSamples);

            // Iterate notes, not samples: only notes that overlap this block
            // are rendered. The previous sample-outer loop walked the whole
            // song for every sample, which stalled the audio thread (and the
            // UI) while sustained notes were sounding.
            for (const auto& note : notes)
            {
                // A tie head is not a new attack: the chain sounds once, from
                // its first note, for the whole chain length. A slide keeps its
                // landing attack (the source glides and the landing is picked),
                // otherwise the sound falls silent between the two notes.
                if (note.isTied)
                    continue;

                const double noteStartSample =
                    static_cast<double>(getSongSampleForBeat(note.startBeat));
                const double playbackBeats = note.playbackDurationBeats > 0.0
                    ? note.playbackDurationBeats
                    : note.durationBeats;
                const double noteLength =
                    juce::jmax(0.08, playbackBeats * samplesPerBeat);
                const double noteEndSample = noteStartSample + noteLength;

                if (noteStartSample < static_cast<double>(songStart))
                    continue; // keep the count-in free of melody notes

                if (noteEndSample <= blockStart || noteStartSample >= blockEnd)
                    continue;

                // A dead note (Guitar Pro X) is never a pitched note: play the
                // recorded string-snap sample instead. It follows the MIDI GTR
                // channel (enabled + volume), stays out of scoring, and the
                // sample was preallocated on the message thread.
                if (note.isMuted)
                {
                    if (! deadNoteSampleLoaded.load(std::memory_order_acquire)
                        || deadNoteSample.getNumSamples() <= 0)
                        continue;

                    const int deadChannels = deadNoteSample.getNumChannels();
                    const double relStart = noteStartSample - blockStart;
                    const int deadFirst = juce::jmax(
                        0, static_cast<int>(std::ceil(relStart)));
                    const double maxLength = static_cast<double>(
                        deadNoteSample.getNumSamples());
                    const int deadLast = juce::jmin(
                        blockSamples,
                        static_cast<int>(std::ceil(relStart + maxLength)));

                    for (int i = deadFirst; i < deadLast; ++i)
                    {
                        const double position =
                            (blockStart + static_cast<double>(i)) - noteStartSample;

                        if (position < 0.0 || position >= maxLength)
                            continue;

                        const int sampleIndex = static_cast<int>(position);

                        for (int channel = 0; channel < channels; ++channel)
                        {
                            const int sourceChannel = juce::jmin(channel, deadChannels - 1);
                            bufferToFill.buffer->addSample(
                                channel, bufferToFill.startSample + i,
                                deadNoteSample.getSample(sourceChannel, sampleIndex)
                                    * backingVolume);
                        }
                    }

                    continue;
                }

                const int first = juce::jmax(
                    0, static_cast<int>(std::ceil(noteStartSample - blockStart)));
                const int last = juce::jmin(
                    blockSamples,
                    static_cast<int>(std::ceil(noteEndSample - blockStart)));

                if (last <= first)
                    continue;

                for (int i = first; i < last; ++i)
                {
                    const double noteElapsedSamples =
                        (blockStart + static_cast<double>(i)) - noteStartSample;

                    if (noteElapsedSamples < 0.0 || noteElapsedSamples >= noteLength)
                        continue;

                    const double t = noteElapsedSamples / sr;
                    const double releaseStart = noteLength * 0.82;
                    const double release = noteElapsedSamples > releaseStart
                        ? juce::jmax(0.0, 1.0 - (noteElapsedSamples - releaseStart) / juce::jmax(1.0, noteLength - releaseStart)) : 1.0;

                    // A bend and a slide are pitch gestures, not new notes: ramp
                    // the playback rate to the target and hold it (a bend can
                    // come back down on release). A slide glides to the exact
                    // destination pitch resolved on the message thread.
                    double pitchOffset = 0.0;
                    if (note.hasBend())
                    {
                        const double gestureSemitones =
                            note.isSlide()
                            && std::abs(note.slidePitchSemitones) > 0.01
                                ? note.slidePitchSemitones
                                : note.bendSemitones;
                        const double beatsElapsed = noteElapsedSamples / samplesPerBeat;
                        const double reach = juce::jmax(0.01, note.bendReachBeats);

                        if (beatsElapsed < reach)
                        {
                            pitchOffset = gestureSemitones * (beatsElapsed / reach);
                        }
                        else if (note.hasBendRelease())
                        {
                            const double releaseBeats = juce::jmax(
                                0.01, note.bendReleaseBeats - note.bendReachBeats);
                            const double intoRelease = juce::jlimit(
                                0.0, 1.0, (beatsElapsed - note.bendReachBeats) / releaseBeats);
                            pitchOffset = gestureSemitones
                                - note.bendReleaseSemitones * intoRelease;
                        }
                        else
                        {
                            pitchOffset = gestureSemitones;
                        }
                    }

                    float noteSample = 0.0f;
                    if (guitarSamplesLoaded.load(std::memory_order_relaxed))
                    {
                        // Recorded clean electric-guitar sample, pitch-shifted from
                        // its nearest mapped key and looped for sustained MIDI notes.
                        noteSample = renderGuitarSample(note.midiNote,
                                                        noteElapsedSamples, sr,
                                                        pitchOffset);
                    }
                    else
                    {
                        // Keep the known-working v28 tone as a fallback when the
                        // optional sample bank has not yet been installed.
                        const double frequency = juce::MidiMessage::getMidiNoteInHertz(note.midiNote)
                            * std::pow(2.0, pitchOffset / 12.0);
                        const double attack = 1.0 - std::exp(-t * 90.0);
                        const double decay = std::exp(-t * 2.7);
                        const double fundamental = std::sin(juce::MathConstants<double>::twoPi * frequency * t);
                        const double second = std::sin(juce::MathConstants<double>::twoPi * frequency * 2.01 * t);
                        const double third = std::sin(juce::MathConstants<double>::twoPi * frequency * 3.02 * t);
                        noteSample = static_cast<float>((fundamental * 0.70 + second * 0.20 + third * 0.10)
                                                       * attack * decay);
                    }

                    const float sample =
                        juce::jlimit(-1.0f, 1.0f,
                                     noteSample * static_cast<float>(release) * backingVolume);

                    for (int channel = 0; channel < channels; ++channel)
                        bufferToFill.buffer->addSample(
                            channel, bufferToFill.startSample + i, sample);
                }
            }
        }
    }

    //==========================================================================
    // Play generated MIDI backing parts. These events are mixed only after clean
    // guitar capture, so they cannot influence pitch detection or scoring.
    if (!externalAudioMixerActive
        && gameState == GameState::Playing
        && ! practiceHeld
        && dailyChallengeLoaded.load(std::memory_order_relaxed)
        && !backingNotes.empty())
    {
        const double sr = cachedSampleRate.load(std::memory_order_relaxed);
        const double currentBpm = bpm.load(std::memory_order_relaxed);
        const uint64_t songStart = gameplayStartSample.load(std::memory_order_relaxed);
        if (sr > 0.0 && currentBpm > 0.0 && currentSample + static_cast<uint64_t>(musicSamples) > songStart)
        {
            const double samplesPerBeat = sr * 60.0 / currentBpm;
            const int channels = outputChannelCount;
            // Beat at the start of the block: note timing follows the tempo
            // anchor, so a mid-song BPM change keeps the position continuous.
            const double blockBeat = getSongBeatForSample(currentSample);
            for (const auto& note : backingNotes)
            {
                const float volume = note.instrument == 1 ? midiBassVolume.load(std::memory_order_relaxed)
                    : note.instrument == 2 ? midiDrumsVolume.load(std::memory_order_relaxed)
                    : note.instrument == 3 ? midiPianoVolume.load(std::memory_order_relaxed)
                                           : midiRhythmGuitarVolume.load(std::memory_order_relaxed);
                const bool enabled = note.instrument == 1 ? midiBassEnabled.load(std::memory_order_relaxed)
                    : note.instrument == 2 ? midiDrumsEnabled.load(std::memory_order_relaxed)
                    : note.instrument == 3 ? midiPianoEnabled.load(std::memory_order_relaxed)
                                           : midiRhythmGuitarEnabled.load(std::memory_order_relaxed);
                if (!enabled || volume <= 0.0001f) continue;
                const double relativeStart = (note.startBeat - blockBeat) * samplesPerBeat;
                const double midiLength = juce::jmax(1.0, note.durationBeats * samplesPerBeat);
                // Drum WAVs are one-shots. Allow cymbals and splashes to ring out
                // naturally even when the MIDI percussion event is very short.
                const double length = note.instrument == 2 ? juce::jmax(midiLength, sr * 3.0) : midiLength;
                const int first = juce::jmax(0, static_cast<int>(std::floor(relativeStart)));
                const int last = juce::jmin(musicSamples, static_cast<int>(std::ceil(relativeStart + length)));
                if (last <= first) continue;
                const double frequency = juce::MidiMessage::getMidiNoteInHertz(note.midiNote);
                const float velocity = static_cast<float>(note.velocity) / 127.0f;
                for (int i = first; i < last; ++i)
                {
                    const double noteSamplePos = static_cast<double>(i) - relativeStart;
                    if (noteSamplePos < 0.0 || noteSamplePos >= length) continue;
                    const double t = noteSamplePos / sr;
                    float sample = 0.0f;
                    if (note.instrument == 4)
                    {
                        // Reuse the app's recorded clean electric-guitar sample bank for chord notes.
                        // Short MIDI durations create tight rhythm-guitar attacks without changing scoring input.
                        sample = guitarSamplesLoaded.load(std::memory_order_relaxed)
                            ? renderGuitarSample(note.midiNote, noteSamplePos, sr)
                            : static_cast<float>(std::sin(juce::MathConstants<double>::twoPi * frequency * t)
                                * std::exp(-t * 9.0) * 0.16);
                        const double releaseStart = length * 0.72;
                        if (noteSamplePos > releaseStart)
                            sample *= static_cast<float>(juce::jlimit(0.0, 1.0,
                                (length - noteSamplePos) / juce::jmax(1.0, length - releaseStart)));
                    }
                    const float sampled = note.instrument == 4 ? 0.0f
                        : renderBackingSample(note.instrument, note.midiNote, noteSamplePos, sr);
                    if (note.instrument != 4 && backingSamplesLoaded[static_cast<size_t>(note.instrument)].load(std::memory_order_relaxed))
                    {
                        sample = sampled;
                        // Natural sample tail for one-shot drums and bass;
                        // piano uses its SFZ loop while the MIDI note is held.
                        if (note.instrument != 3 && noteSamplePos > length * 0.82)
                            sample *= static_cast<float>(juce::jlimit(0.0, 1.0, (length-noteSamplePos) / juce::jmax(1.0, length*0.18)));
                    }
                    else if (note.instrument == 1)
                    {
                        const double env = std::min(1.0, t * 80.0) * std::exp(-t * 1.8);
                        sample = static_cast<float>((std::sin(juce::MathConstants<double>::twoPi * frequency * t) * 0.82
                            + std::sin(juce::MathConstants<double>::twoPi * frequency * 2.0 * t) * 0.18) * env * 0.30);
                    }
                    else if (note.instrument == 3)
                    {
                        const double env = std::exp(-t * 3.8) * std::min(1.0, t * 100.0);
                        sample = static_cast<float>((std::sin(juce::MathConstants<double>::twoPi * frequency * t) * 0.68
                            + std::sin(juce::MathConstants<double>::twoPi * frequency * 2.76 * t) * 0.22
                            + std::sin(juce::MathConstants<double>::twoPi * frequency * 4.1 * t) * 0.10) * env * 0.20);
                    }
                    else if (note.instrument == 2)
                    {
                        // Do not replace the requested acoustic WAV kit with a synthesized drum.
                        sample = 0.0f;
                    }
                    sample *= volume * velocity;
                    for (int channel = 0; channel < channels; ++channel)
                        bufferToFill.buffer->addSample(channel, bufferToFill.startSample + i, sample);
                }
            }
        }
    }

    //==========================================================================
// Play metronome
//
// Play the loaded WAV sample continuously across the audio block.
// The playback position is advanced for every output sample.

    if (! practiceHeld
        && metronomeSamplesRemaining > 0)
    {
        const auto& buffer =
            metronomePlayingAccent
            ? metronomeAccentBuffer
            : metronomeNormalBuffer;

        const float mixerVolume = metronomeMixerEnabled.load(std::memory_order_relaxed)
            ? metronomeMixerVolume.load(std::memory_order_relaxed)
            : 0.0f;
        const float volume = mixerVolume * (metronomePlayingAccent ? 0.30f : 0.18f);

        const int availableSamples =
            buffer.getNumSamples()
            - metronomePlaybackPosition;

        const int outputOffset =
            juce::jlimit(
                0,
                musicSamples,
                metronomeBlockOffset);

        const int samplesToPlay =
            std::min(
                metronomeSamplesRemaining,
                std::min(
                    availableSamples,
                    musicSamples - outputOffset));

        if (samplesToPlay > 0)
        {
            for (int i = 0;
                i < samplesToPlay;
                ++i)
            {
                const float metronomeSample =
                    volume
                    * buffer.getSample(
                        0,
                        metronomePlaybackPosition + i);

                for (int channel = 0;
                    channel < outputChannelCount;
                    ++channel)
                {
                    bufferToFill.buffer->addSample(
                        channel,
                        bufferToFill.startSample + outputOffset + i,
                        metronomeSample);
                }
            }

            metronomePlaybackPosition +=
                samplesToPlay;

            metronomeSamplesRemaining -=
                samplesToPlay;
        }

        // Safety: never leave the playback position outside the WAV.
        if (metronomePlaybackPosition >=
            buffer.getNumSamples())
        {
            metronomePlaybackPosition = 0;
            metronomeSamplesRemaining = 0;
        }
    }

    //==========================================================================
    // Practice gate commit
    //
    // The musical layers above were rendered only up to the gate sample, so
    // the transport is now exactly on the target note. Freezing here, in the
    // audio callback, keeps the stop independent of the 30 Hz UI timer and of
    // the device output latency. Input capture, pitch analysis and the guitar
    // monitor keep running: the player must hear themselves to perform the
    // target.

    if (practiceGateReached
        && ! practiceHeld
        && gameState == GameState::Playing
        && practiceActive.load(std::memory_order_relaxed))
    {
        // Disarm first: releasePracticeTransport() re-arms for the next
        // target and must not observe this gate again.
        practiceGateArmed.store(false, std::memory_order_relaxed);

        // The playhead stops on the target beat, not on the rendered block
        // end, so the highlighted note is the one the player has to play.
        currentPlayheadBeat.store(
            getSongBeatForSample(practiceGateValue),
            std::memory_order_relaxed);

        // The tablature must stay on the target note while the transport is
        // held, not on the pre-gate position (which is one output latency
        // behind on a large buffer).
        audiblePlayheadBeat.store(
            getSongBeatForSample(practiceGateValue),
            std::memory_order_relaxed);

        practiceHoldStartSample.store(
            practiceGateValue,
            std::memory_order_relaxed);

        practiceHoldActive.store(
            true,
            std::memory_order_release);
    }

    // Mixed last so the distortion, stems and backing cannot process or
    // cancel the UI sounds or the received voice. Both renderers only read
    // preallocated buffers: no allocation, locks or I/O in the callback.
    renderVoiceAndUiSounds();
}

void MainComponent::releaseResources()
{
    // The audio callback is shutting down; the VST host must stop touching the
    // plugin until the next prepareForDevice(). Atomic store only.
    vstHost.suspendProcessing();
}

void MainComponent::initialiseAudio()
{
    //==========================================================================
    // Restore audio device settings and the server-hosted sound pack

    auto savedState =
        appProperties.getUserSettings()
        ->getXmlValue(
            "AudioDeviceState");

    // The sound pack is downloaded from the server, never read from a local
    // D:\GuitarBattle\... path.  A validated cache is decoded before the audio
    // device starts; otherwise the built-in fallbacks are used until the
    // background refresh finishes.
    const auto cachedManifest = ClientAssets::readCachedManifest();
    clientAssetsReady = ClientAssets::cacheMatches(cachedManifest);
    clientAssetsRoot = clientAssetsReady ? ClientAssets::currentRoot()
                                         : juce::File();

    loadGuitarSampleBank(clientAssetsRoot);
    loadBackingSampleBanks(clientAssetsRoot);
    loadMetronomeSamples(clientAssetsRoot);

    // Song stems are loaded when a catalogue entry is selected.

    deviceManager.addChangeListener(this);
    if (voiceChat == nullptr)
        voiceChat = std::make_unique<VoiceChat>();

    voiceChat->setMonitorEnabled (true);

    startAudioDevice(savedState.get());

    if (auto* settings = appProperties.getUserSettings())
    {
        // A headset exposes fewer inputs than the interface the preference
        // was saved on. Keep the saved value for the next device, but never
        // point voice capture at a channel this device does not have.
        int savedMic = settings->getIntValue ("MicInputChannel", -1);
        auto* device = deviceManager.getCurrentAudioDevice();
        const int availableInputs = device != nullptr
            ? device->getInputChannelNames().size()
            : 0;

        if (savedMic >= 0
            && (savedMic >= availableInputs
                || ! ensureInputChannelEnabled (savedMic)))
            savedMic = -1;

        preferredMicChannel.store (savedMic, std::memory_order_relaxed);
    }

    startClientAssetRefresh();

    //==========================================================================
    // Start pitch thread

    // Below normal priority: pitch analysis must yield to the message and
    // audio threads so dense analysis never stalls the interface.
    pitchThread->startThread(juce::Thread::Priority::low);
}
