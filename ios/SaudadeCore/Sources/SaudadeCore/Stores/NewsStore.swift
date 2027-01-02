import Foundation
import Observation

/// What is new, since a moment. Opening the screen changes nothing: what it shows counts as seen when
/// the owner leaves it or says so.
@MainActor @Observable
public final class NewsStore {
    public enum Part: Sendable { case people, conversations, groups }

    public let page = Loader<News>()
    public var period = NewsPeriod.lastVisit {
        didSet { if period != oldValue { Task { await load() } } }
    }
    private let api: API
    /// What was seen before the owner left the screen: put back when they return to it.
    @ObservationIgnored private var left: SeenChange?
    @ObservationIgnored private var saidSeen = false
    @ObservationIgnored private var growing: Set<Part> = []
    @ObservationIgnored private var last: Task<Void, Never>?

    public init(api: API) { self.api = api }

    public func load() async {
        await last?.value
        await page.load { [api, period] in try await api.news(period) }
    }

    /// The next ones of a list. The others stay as they are.
    public func more(_ part: Part) async {
        guard !growing.contains(part), let shown = page.value else { return }
        let (from, hasMore) = switch part {
        case .people: (shown.people.items.count, shown.people.hasMore)
        case .conversations: (shown.conversations.items.count, shown.conversations.hasMore)
        case .groups: (shown.groups.items.count, shown.groups.hasMore)
        }
        guard hasMore else { return }
        growing.insert(part)
        defer { growing.remove(part) }
        let asked = period
        guard let found = try? await api.news(asked, part, from: from), asked == period, var now = page.value, now.now == shown.now else { return }
        switch part {
        case .people: now.people.add(found.people)
        case .conversations: now.conversations.add(found.conversations)
        case .groups: now.groups.add(found.groups)
        }
        page.set(now)
    }

    /// Everything until now is seen. Gives what takes it back.
    public func markSeen() async throws -> SeenChange {
        let change = try await api.markSeen(until: page.value?.now)
        (saidSeen, left) = (true, nil)
        await load()
        return change
    }

    public func takeBack(_ change: SeenChange) async throws {
        try await api.restoreSeen(change.before)
        saidSeen = false
        await load()
    }

    /// The screen went away: to another one it opened, or for good.
    public func leave() {
        guard let now = page.value?.now else { return }
        inTurn { [api] in
            if self.left == nil, !self.saidSeen { self.left = try? await api.markSeen(until: now) }
        }
    }

    /// The screen is back, and with it the same period as before.
    public func comeBack() {
        inTurn { [api] in
            if let change = self.left, (try? await api.restoreSeen(change.before)) != nil { self.left = nil }
        }
    }

    private func inTurn(_ work: @escaping @MainActor () async -> Void) {
        let before = last
        last = Task {
            await before?.value
            await work()
        }
    }

    /// For the tests: everything asked for so far has ended.
    func settled() async { await last?.value }
}
