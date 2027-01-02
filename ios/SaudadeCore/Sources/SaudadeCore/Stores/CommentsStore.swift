import Foundation
import Observation

/// What the owner wrote about the screens, newest first.
@MainActor @Observable
public final class CommentsStore {
    public let page = Loader<CommentsPage>()
    private let api: API

    public init(api: API) { self.api = api }

    public func load() async { await page.load { [api] in try await api.comments() } }

    public func settle(_ comment: Comment, _ isSettled: Bool) async throws {
        try await api.settle(comment, isSettled)
        await load()
    }

    /// Gives what puts it back.
    public func erase(_ comment: Comment) async throws -> [JSONValue] {
        let removed = try await api.erase(comment).removed
        await load()
        return [removed]
    }

    public func putBack(_ removed: [JSONValue]) async throws {
        for one in removed { try await api.putBack(one) }
        await load()
    }
}
