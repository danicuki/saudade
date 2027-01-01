import Foundation
import Observation

/// What a long list is asked for: the words typed and the filters.
public protocol Search: Hashable, Sendable {
    associatedtype Page: PageOfRows
    var words: String { get set }
    func ask(_ api: API, page: Int) async throws -> Page
}

/// One page of a long list.
public protocol PageOfRows: Sendable {
    associatedtype Row: Identifiable & Sendable where Row.ID == String
    var total: Int { get }
    var page: Int { get }
    var rows: [Row] { get }
}

/// A long list: the words and filters asked for, and the pages that came so far.
@MainActor @Observable
public final class SearchStore<Query: Search> {
    public internal(set) var rows: [Query.Page.Row] = []
    public internal(set) var total: Int?
    /// The last answer, for what it says apart from its rows.
    public private(set) var answer: Query.Page?
    public private(set) var failure: Failure?
    public private(set) var isLoading = false
    public private(set) var isLoadingMore = false

    /// Changing it asks again: at once for a filter, after a short rest while words are typed.
    public var query: Query {
        didSet {
            guard query != oldValue else { return }
            var sameButWords = oldValue
            sameButWords.words = query.words
            search(after: sameButWords == query && !query.words.isEmpty ? typingRest : .zero)
        }
    }

    let api: API
    private let typingRest: Duration
    @ObservationIgnored private var page = 1
    @ObservationIgnored private var asking: Task<Void, Never>?

    public init(api: API, query: Query, typingRest: Duration = .milliseconds(300)) {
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
                let answer = try await query.ask(api, page: 1)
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
                let answer = try await query.ask(api, page: page + 1)
                try Task.checkCancellation()
                take(answer, first: false)
            } catch {
                finish(error)
            }
        }
    }

    private func take(_ answer: Query.Page, first: Bool) {
        if first {
            rows = answer.rows
            page = 1
        } else {
            let here = Set(rows.map(\.id))   // a row that moved between pages meanwhile
            rows += answer.rows.filter { !here.contains($0.id) }
            page = answer.page
        }
        total = answer.rows.isEmpty && !first ? rows.count : answer.total
        self.answer = answer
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
}
