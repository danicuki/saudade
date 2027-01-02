import Foundation
import Observation

/// The archives, and what is worked out again from them. One work at a time, as on the computer.
@MainActor @Observable
public final class SourcesStore {
    public let page = Loader<SourcesPage>()
    public let work: MapWork
    public private(set) var voice: VoiceStatus?
    private let api: API
    private let pause: Duration
    @ObservationIgnored private var listening: Task<Void, Never>?

    public init(api: API, pause: Duration = .seconds(1.5)) {
        (self.api, self.pause) = (api, pause)
        work = MapWork(api: api, pause: pause)
        work.atEnd = { [weak self] in await self?.load() }
    }

    public func load() async {
        await page.load { [api] in try await api.sources() }
        if let job = page.value?.job, job.isRunning, job.id != work.ended { work.watch(job.id) }
        await lookAtVoice()
    }

    public func run(_ step: SourcesPage.Step) async throws { try await work.start { try await $0.update(step.key) } }
    /// The quick steps, in order, after a safety copy.
    public func runAll() async throws { try await work.start { try await $0.update("tudo_rapido") } }

    /// It stops at the end of what it is doing; what is done stays done.
    public func stop() async throws {
        if let id = work.job?.id { try await api.stop(job: id) }
    }

    // MARK: Voice messages

    public func writeVoices(failedToo: Bool = false) async throws {
        try await api.writeVoices(failedToo: failedToo)
        await lookAtVoice()
    }

    public func stopVoices() async throws {
        try await api.stopVoices()
        await lookAtVoice()
    }

    /// Asks once, and again while the computer is at it and the screen is open.
    private func lookAtVoice() async {
        if let found = try? await api.voiceStatus() { voice = found }
        guard listening == nil, voice?.job?.isRunning == true else { return }
        listening = Task { [weak self, api, pause] in
            while !Task.isCancelled {
                try? await Task.sleep(for: pause)
                guard !Task.isCancelled, let self else { return }
                if let found = try? await api.voiceStatus() { voice = found }
                if voice?.job?.isRunning != true { break }
            }
            self?.listening = nil
            // The numbers of each archive changed with it.
            if !Task.isCancelled, let self { await page.load { try await api.sources() } }
        }
    }

    /// The screen went away. The computer goes on.
    public func leave() {
        listening?.cancel()
        listening = nil
    }
}
