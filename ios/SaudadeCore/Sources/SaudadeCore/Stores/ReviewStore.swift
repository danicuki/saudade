import Foundation
import Observation

/// Questions to the owner, one at a time: an answer brings the next one, and the last answers can
/// be taken back in order.
@MainActor @Observable
public final class Queue<Item: Identifiable & Sendable> where Item.ID: Sendable {
    public typealias Undo = @Sendable () async throws -> Void
    public typealias Ask = @Sendable () async throws -> (items: [Item], total: Int)

    public private(set) var waiting: [Item] = []
    /// Put aside for now; they come back when the owner asks for them.
    public private(set) var skipped: [Item] = []
    /// How many the computer has, with the ones not here yet.
    public private(set) var total = 0
    public private(set) var hasLoaded = false
    public private(set) var failure: Failure?
    /// An answer is on its way: no second answer to the same question.
    public private(set) var isSaving = false
    private var given: [(items: [Item], undo: Undo)] = []
    @ObservationIgnored private var turn = 0
    @ObservationIgnored private var ask: Ask

    public init(_ ask: @escaping Ask) { self.ask = ask }

    public var current: Item? { waiting.first }
    public var canUndo: Bool { !given.isEmpty && !isSaving }

    public func load() async {
        turn += 1
        let mine = turn
        do {
            let page = try await ask()
            guard mine == turn else { return }
            let aside = Set(skipped.map(\.id))
            waiting = page.items.filter { !aside.contains($0.id) }
            skipped = page.items.filter { aside.contains($0.id) }
            total = page.total
            failure = nil
            hasLoaded = true
        } catch {
            guard mine == turn else { return }
            if !error.isCancellation { failure = Failure(error) }
        }
    }

    /// Other questions of the same kind.
    public func change(_ ask: @escaping Ask) async {
        self.ask = ask
        (waiting, skipped, hasLoaded) = ([], [], false)
        await load()
    }

    public func skip() {
        guard !isSaving, !waiting.isEmpty else { return }
        skipped.append(waiting.removeFirst())
    }

    public func lookAgain() {
        waiting += skipped
        skipped = []
    }

    /// Saves an answer to the question on top. `also` are the others it answers too.
    public func answer(also: (Item) -> Bool = { _ in false }, _ save: () async throws -> Undo?) async throws {
        guard !isSaving, let item = waiting.first else { return }
        isSaving = true
        defer { isSaving = false }
        let undo = try await save()
        turn += 1   // a list asked for before this answer still has the question
        let gone = waiting.filter { $0.id == item.id || also($0) }
        let ids = Set(gone.map(\.id))
        waiting.removeAll { ids.contains($0.id) }
        total = max(0, total - gone.count)
        if let undo { given.append((gone, undo)) }
        if waiting.isEmpty, total > skipped.count { await load() }
    }

    /// Takes the last answer back, and asks the question again.
    public func undo() async throws {
        guard canUndo, let last = given.last else { return }
        isSaving = true
        defer { isSaving = false }
        try await last.undo()
        turn += 1
        given.removeLast()
        let here = Set(waiting.map(\.id))
        let back = last.items.filter { !here.contains($0.id) }
        waiting = back + waiting
        total += back.count
    }
}

/// The entries of one name put in piles, one pile for each person.
public struct Piles: Equatable, Sendable {
    public private(set) var number: [Int: Int]
    private let order: [Int]

    /// Each entry on its own: nothing is joined until the owner says so.
    public init(_ identities: [Int]) {
        order = identities
        number = Dictionary(identities.enumerated().map { ($1, $0 + 1) }) { first, _ in first }
    }

    public var people: Int { Set(number.values).count }

    public subscript(identity: Int) -> Int {
        get { number[identity] ?? 1 }
        set { put(identity, in: newValue) }
    }

    public mutating func put(_ identity: Int, in pile: Int) {
        number[identity] = pile
        // The numbers stay 1, 2, 3… in the order of the list.
        let used = order.compactMap { number[$0] }.withoutRepeats
        number = number.mapValues { (used.firstIndex(of: $0) ?? 0) + 1 }
    }

    public mutating func join() { number = number.mapValues { _ in 1 } }
    public mutating func separate() { self = Piles(order) }

    /// What the computer saves: same person inside a pile, different people across piles.
    public var lists: [[Int]] { (1...max(1, people)).map { pile in order.filter { number[$0] == pile } } }
}

/// A list of pairs the computer is almost certain about, answered at once.
@MainActor @Observable
public final class LikelyStore {
    public enum Choice: String, CaseIterable, Sendable { case same, different, skip }

    public let page = Loader<LikelyPage>()
    public var choices: [Int: Choice] = [:]
    public private(set) var isSaving = false
    private var lastUndo: [JSONValue] = []
    private let api: API

    public init(api: API) { self.api = api }

    public var canUndo: Bool { !lastUndo.isEmpty && !isSaving }

    public func load() async {
        await page.load { [api] in try await api.likelyPairs() }
        let items = page.value?.items ?? []
        choices = Dictionary(items.map { ($0.id, choices[$0.id] ?? ($0.start == "diff" ? .different : .same)) }) { first, _ in first }
    }

    public func count(_ choice: Choice) -> Int { (page.value?.items ?? []).filter { choices[$0.id] == choice }.count }

    /// Saves every pair not skipped. Gives how many.
    @discardableResult
    public func save() async throws -> Int {
        let decided = (page.value?.items ?? []).filter { choices[$0.id] != .skip }
        guard !isSaving, !decided.isEmpty else { return 0 }
        isSaving = true
        defer { isSaving = false }
        lastUndo = try await api.decide(decided.map { ($0, choices[$0.id] == .same) }).undo
        await load()
        return decided.count
    }

    public func undo() async throws {
        guard canUndo else { return }
        isSaving = true
        defer { isSaving = false }
        try await api.undoDecisions(lastUndo)
        lastUndo = []
        await load()
    }
}

/// A work on the computer that changes the map, seen from here: it goes on when the app is closed.
@MainActor @Observable
public final class MapWork {
    public private(set) var job: MapJob?
    /// What the last one said at its end, or why it failed.
    public internal(set) var outcome: Outcome?
    /// What the last one that ended well left.
    private(set) var result: MapJob.Result?
    /// The last one that ended well, to ask for more about it.
    public private(set) var ended: String?
    /// What to do when one ends, whatever screen is open then.
    @ObservationIgnored var atEnd: (@MainActor () async -> Void)?
    private let api: API
    private let pause: Duration
    @ObservationIgnored private var following: Task<Void, Never>?

    public enum Outcome: Equatable, Sendable {
        case done(ServerText?)
        case failed(String)
    }

    public init(api: API, pause: Duration = .seconds(1)) { (self.api, self.pause) = (api, pause) }

    public var isRunning: Bool { following != nil }

    /// Finds a work that runs already, whoever started it. `isWanted`: only such a one.
    public func look(where isWanted: @MainActor (MapJob) -> Bool = { _ in true }) async {
        guard following == nil, let found = try? await api.currentJob(), found.isRunning, following == nil, isWanted(found) else { return }
        job = found
        follow(found.id)
    }

    /// Follows a work that runs already, when it is known which.
    public func watch(_ id: String) {
        if following == nil { follow(id) }
    }

    public func start(_ begin: (API) async throws -> Started) async throws {
        outcome = nil
        follow(try await begin(api).job)
    }

    private func follow(_ id: String) {
        following?.cancel()
        following = Task { [api, pause] in
            do {
                try await api.follow(id, every: pause) { job = $0 } away: { _ in }
                ended = job?.status == "done" ? id : nil
                result = ended == nil ? nil : job?.result
                outcome = job?.status == "done" ? .done(job?.result?.message) : .failed(job?.error ?? "")
            } catch {
                guard !Task.isCancelled else { return }
                if case .refused(let text, _) = Failure(error) { outcome = .failed(text) }
            }
            job = nil
            following = nil
            await atEnd?()
        }
    }
}
