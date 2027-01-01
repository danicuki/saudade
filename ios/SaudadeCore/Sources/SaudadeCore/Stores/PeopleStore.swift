import Foundation
import Observation

/// The list of people: the words and filters asked for, and the pages that came so far.
@MainActor @Observable
public final class PeopleStore {
    public private(set) var rows: [PersonRow] = []
    public private(set) var total: Int?
    /// People kept on the computer with no direct conversation, which the list leaves out.
    public private(set) var storedOut = 0
    public private(set) var genders: GenderCounts?
    public private(set) var failure: Failure?
    public private(set) var isLoading = false
    public private(set) var isLoadingMore = false

    /// Changing it asks again: at once for a filter, after a short rest while words are typed.
    public var query: PeopleQuery {
        didSet {
            guard query != oldValue else { return }
            var sameButWords = oldValue
            sameButWords.words = query.words
            search(after: sameButWords == query && !query.words.isEmpty ? typingRest : .zero)
        }
    }

    private let api: API
    private let typingRest: Duration
    @ObservationIgnored private var page = 1
    @ObservationIgnored private var asking: Task<Void, Never>?

    public init(api: API, query: PeopleQuery = PeopleQuery(), typingRest: Duration = .milliseconds(300)) {
        self.api = api
        self.query = query
        self.typingRest = typingRest
    }

    public var hasMore: Bool { rows.count < total ?? 0 }

    /// Asks for the first page again and waits for it.
    public func reload() async {
        search(after: .zero)
        await asking?.value
    }

    /// Asks only when there is nothing yet (the screen came back).
    public func loadIfNeeded() async {
        if total == nil, asking == nil { await reload() }
    }

    private func search(after rest: Duration) {
        asking?.cancel()   // the late answer to the earlier words never lands
        isLoading = true
        isLoadingMore = false
        asking = Task { [api, query] in
            do {
                if rest > .zero { try await Task.sleep(for: rest) }
                let answer = try await api.people(query)
                try Task.checkCancellation()
                take(answer, first: true)
            } catch {
                finish(error)
            }
        }
    }

    /// The next page, when the person reaches the end of the list.
    public func loadMore() {
        guard hasMore, !isLoading, !isLoadingMore else { return }
        isLoadingMore = true
        asking = Task { [api, query, page] in
            do {
                let answer = try await api.people(query, page: page + 1)
                try Task.checkCancellation()
                take(answer, first: false)
            } catch {
                finish(error)
            }
        }
    }

    private func take(_ answer: PeoplePage, first: Bool) {
        if first {
            rows = answer.rows
            page = 1
        } else {
            let here = Set(rows.map(\.uid))   // somebody who moved between pages meanwhile
            rows += answer.rows.filter { !here.contains($0.uid) }
            page = answer.page
        }
        total = answer.rows.isEmpty && !first ? rows.count : answer.total
        storedOut = answer.storedOut
        genders = answer.genders
        finish(nil)
    }

    private func finish(_ error: (any Error)?) {
        guard !Task.isCancelled else { return }   // a newer question is on its way and owns the state
        if let error {
            guard !error.isCancellation else { return }
            failure = Failure(error)
        } else {
            failure = nil
        }
        isLoading = false
        isLoadingMore = false
    }

    /// Does something to one person of the list and shows it in the row. Returns what undoes it.
    public func act(_ action: API.Action, on uid: String) async throws -> [JSONValue] {
        let result = try await api.act(action, on: [uid])
        for change in result.updated {
            guard let place = rows.firstIndex(where: { $0.uid == change.uid }) else { continue }
            if let kind = change.kindCode, kind != "pessoa" {
                rows.remove(at: place)   // companies and robots have a screen of their own
                total = total.map { max(0, $0 - 1) }
            } else {
                rows[place].apply(change)
            }
        }
        return result.undo
    }

    public func undo(_ items: [JSONValue]) async throws {
        try await api.undo(items)
        await reload()
    }
}
