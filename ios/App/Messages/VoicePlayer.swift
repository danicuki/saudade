import AVFoundation
import Observation
import SaudadeCore
import SwiftUI

/// Plays the voice messages of a conversation, one at a time. The sound stays in memory.
@MainActor @Observable
final class VoicePlayer {
    enum Step: Equatable { case loading, playing, paused }

    private(set) var sound: String?
    private(set) var step: Step?
    /// From 0 to 1.
    private(set) var progress = 0.0
    private(set) var trouble: [String: String] = [:]

    private let api: API
    @ObservationIgnored private var player: AVAudioPlayer?
    @ObservationIgnored private var work: Task<Void, Never>?

    init(api: API) { self.api = api }

    /// Plays this sound, pauses it, or goes on with it.
    func toggle(_ sound: String) {
        if self.sound == sound, let player {
            if step == .playing {
                player.pause()
                step = .paused
            } else {
                follow(player)
            }
            return
        }
        stop()
        self.sound = sound
        step = .loading
        trouble[sound] = nil
        work = Task {
            do {
                let data = try await api.voice(sound)
                try Task.checkCancellation()
                guard let player = try? AVAudioPlayer(data: data), player.prepareToPlay() else {
                    return fail(sound, String(localized: "This iPhone cannot play this sound."))
                }
                self.player = player
                try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .spokenAudio)
                follow(player)
            } catch {
                if !Task.isCancelled { fail(sound, Trouble(Failure(error)).title) }
            }
        }
    }

    /// Plays and moves the bar until the sound ends or is paused.
    private func follow(_ player: AVAudioPlayer) {
        guard player.play(), let sound else { return fail(sound ?? "", String(localized: "This iPhone cannot play this sound.")) }
        step = .playing
        work = Task {
            while player.isPlaying, !Task.isCancelled {
                progress = player.duration > 0 ? player.currentTime / player.duration : 0
                try? await Task.sleep(for: .milliseconds(100))
            }
            if !Task.isCancelled, self.sound == sound, step == .playing { stop() }
        }
    }

    private func fail(_ sound: String, _ text: String) {
        stop()
        trouble[sound] = text
    }

    func stop() {
        work?.cancel()
        work = nil
        if player != nil {
            player?.stop()
            player = nil
            try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        }
        sound = nil
        step = nil
        progress = 0
    }
}

/// A voice message: its sound, when it came with the archive, and always its words when the computer
/// wrote them down.
struct VoiceBody: View {
    let message: Message
    let words: String
    @Environment(VoicePlayer.self) private var voice

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 10) {
                if let sound = message.playable {
                    Button { voice.toggle(sound) } label: {
                        ZStack {
                            if step(sound) == .loading { ProgressView() } else {
                                Image(systemName: step(sound) == .playing ? "pause.circle.fill" : "play.circle.fill").font(.title)
                            }
                        }
                        .frame(width: 44, height: 44)
                        .contentShape(.rect)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(step(sound) == .playing ? Text("Pause") : Text("Play the voice message"))
                    .accessibilityIdentifier("play")
                    ProgressView(value: voice.sound == sound ? voice.progress : 0).accessibilityHidden(true)
                } else {
                    Image(systemName: "waveform").accessibilityHidden(true)
                }
                Text(verbatim: message.seconds.map(Words.clock) ?? String(localized: "Voice message")).font(.footnote).monospacedDigit()
            }
            if let trouble = message.playable.flatMap({ voice.trouble[$0] }) { Text(verbatim: trouble).font(.footnote) }
            if let transcript = message.transcript {
                Text(transcript.marked(words)).fixedSize(horizontal: false, vertical: true)
                Label("Written down by your computer", systemImage: "text.quote").font(.caption2).opacity(0.75)
            } else {
                Text("Not written down yet.").font(.footnote).opacity(0.75)
            }
            if message.playable == nil { Text("The sound did not come in the archive.").font(.footnote).opacity(0.75) }
        }
        .tint(message.fromMe ? .white : .ember)
    }

    private func step(_ sound: String) -> VoicePlayer.Step? { voice.sound == sound ? voice.step : nil }
}
