import Foundation
import Observation

/// A question to the archive.
public struct Question: Sendable, Equatable {
    public var text: String
    public var person: PersonLink?
    public var groups = true
    /// Many searches, minutes instead of seconds.
    public var deep = false

    public init(_ text: String = "", person: PersonLink? = nil, groups: Bool = true, deep: Bool = false) {
        (self.text, self.person, self.groups, self.deep) = (text, person, groups, deep)
    }

    public var isReady: Bool { text.trimmingCharacters(in: .whitespacesAndNewlines).count >= 3 }
}

/// The questions asked from this phone. The computer does the work, so a question goes on when the
/// app is closed: coming back, the app asks how it went. Only the numbers of the works are kept on
/// the phone, and the computer gives the question back with its answer.
@MainActor @Observable
public final class AskStore {
    public private(set) var asked: [Asked] = []

    /// Where the numbers of the last works are kept.
    public struct Memory: Sendable {
        let load: @Sendable () -> [String]
        let save: @Sendable ([String]) -> Void
        public init(load: @escaping @Sendable () -> [String], save: @escaping @Sendable ([String]) -> Void) {
            (self.load, self.save) = (load, save)
        }
        public static let none = Memory(load: { [] }, save: { _ in })
    }

    private let api: API
    private let memory: Memory
    private let pause: Duration
    @ObservationIgnored private var isBack = false
    static let kept = 12

    public init(api: API, memory: Memory = .none, pause: Duration = .milliseconds(700)) {
        self.api = api
        self.memory = memory
        self.pause = pause
    }

    /// Asks, and follows the answer. Fails when the computer does not take the question.
    @discardableResult
    public func ask(_ question: Question) async throws -> Asked {
        let started = try await api.ask(question)
        let one = Asked(id: started.job, question: question, api: api, pause: pause)
        asked.insert(one, at: 0)
        keep()
        one.follow()
        return one
    }

    /// Brings back the questions of the last time the app was open.
    public func comeBack() async {
        guard !isBack else { return }
        isBack = true
        for id in memory.load() where !asked.contains(where: { $0.id == id }) {
            do {
                let job = try await api.askJob(id)
                let one = Asked(id: id, question: nil, api: api, pause: pause)
                one.take(job)
                asked.append(one)
                one.follow()
            } catch Failure.refused {
                continue   // the computer was started again since: it is gone
            } catch {
                isBack = false
                return   // not reachable now: next time
            }
        }
        keep()
    }

    public func forget(_ one: Asked) {
        one.leave()
        asked.removeAll { $0 === one }
        keep()
    }

    private func keep() {
        if asked.count > Self.kept { asked.removeLast(asked.count - Self.kept) }
        memory.save(asked.map(\.id))
    }

    /// One question with its answer, or how far it is.
    @MainActor @Observable
    public final class Asked: Identifiable, Hashable {
        public nonisolated let id: String
        public private(set) var question: Question?
        public private(set) var job: AskJob?
        public private(set) var answer: Answer?
        /// The computer could not answer, in its words when it has some.
        public private(set) var trouble: String?
        /// The phone cannot ask how it goes now. It goes on trying.
        public private(set) var failure: Failure?
        public private(set) var isStopping = false
        private let api: API
        private let pause: Duration
        @ObservationIgnored private var following: Task<Void, Never>?

        init(id: String, question: Question?, api: API, pause: Duration) {
            (self.id, self.question, self.api, self.pause) = (id, question, api, pause)
        }

        public nonisolated static func == (one: Asked, other: Asked) -> Bool { one === other }
        public nonisolated func hash(into hasher: inout Hasher) { hasher.combine(id) }

        public var isWaiting: Bool { answer == nil && trouble == nil }
        /// How far it is, from 0 to 1, when the computer says.
        public var progress: Double? {
            guard let job, let total = job.total, total > 0 else { return nil }
            return min(1, Double(job.done) / Double(total))
        }

        func take(_ job: AskJob) {
            self.job = job
            failure = nil
            guard !job.isRunning else { return }
            if let found = job.answer {
                answer = found
                if question == nil { question = Question(found.question, person: found.person.map { PersonLink(uid: $0.uid, name: $0.name) }, deep: found.isResearch) }
            } else {
                trouble = job.error ?? ""
            }
        }

        /// Asks how it goes until it ends. While the phone sleeps this sleeps too, and goes on after.
        func follow() {
            guard isWaiting, following == nil else { return }
            following = Task { [api, id, pause] in
                do {
                    try await api.follow(id, every: pause) { take($0) } away: { failure = $0 }
                } catch {
                    if case .refused(let text, _) = Failure(error) { trouble = text }   // the computer no longer knows it
                }
                following = nil
            }
        }

        func leave() { following?.cancel() }

        /// Ends a research: the answer uses what was found until now.
        public func stop() async throws {
            isStopping = true
            do {
                try await api.stop(job: id)
            } catch {
                isStopping = false
                throw error
            }
        }

        /// The owner says whether the answer is right; nil takes it back.
        public func judge(right: Bool?, expected: String? = nil) async throws {
            let verdict = try await api.judgeAnswer(job: id, right: right, expected: expected)
            answer = answer?.with(verdict)
        }
    }
}

extension Answer {
    func with(_ verdict: Verdict) -> Answer {
        var out = self
        out.verdict = verdict.code == nil ? nil : verdict
        return out
    }
}

/// The index the questions search: what it covers, and its building.
@MainActor @Observable
public final class IndexStore {
    public let status = Loader<MemoryStatus>()
    public private(set) var job: IndexJob?
    /// Why the last building ended before its time.
    public private(set) var trouble: String?
    public private(set) var isStopping = false
    private let api: API
    private let pause: Duration
    @ObservationIgnored private var following: Task<Void, Never>?

    public init(api: API, pause: Duration = .seconds(1)) { (self.api, self.pause) = (api, pause) }

    public var isBuilding: Bool { job?.isRunning == true }

    /// Also finds a building that was started before, here or on the computer.
    public func load() async {
        await status.load { [api] in try await api.memoryStatus() }
        if let running = status.value?.job, running.isRunning, running.meta.kindCode == "memoria_index" { follow(running.id) }
    }

    public func build(meaning: Bool) async throws {
        trouble = nil
        follow(try await api.buildIndex(meaning: meaning).job)
    }

    public func stop() async throws {
        guard let job, job.isRunning else { return }
        isStopping = true
        do {
            try await api.stop(job: job.id)
        } catch {
            isStopping = false
            throw error
        }
    }

    private func follow(_ id: String) {
        guard following == nil else { return }
        following = Task { [api, pause] in
            do {
                try await api.follow(id, every: pause) { job = $0 } away: { _ in }
                trouble = job?.error
            } catch {
                if case .refused(let text, _) = Failure(error) { trouble = text }
            }
            job = nil
            isStopping = false
            following = nil
            await status.load { [api] in try await api.memoryStatus() }
        }
    }
}
