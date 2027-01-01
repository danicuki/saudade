import Foundation
import Observation

/// One of the owner's lists on a screen: its people, and what changes it.
@MainActor @Observable
public final class ListStore {
    public let page = Loader<ListPage>()
    public let id: Int
    let api: API

    public init(api: API, id: Int) { (self.api, self.id) = (api, id) }

    public func load() async { await page.load { [api, id] in try await api.list(id) } }

    /// Puts somebody in the list or takes them out. Returns what the owner had said before.
    public func set(_ uid: String, member: Bool) async throws -> MemberChange {
        let change = try await api.setInList(uid, list: id, member: member)
        await load()
        return change
    }

    public func takeBack(_ change: MemberChange) async throws {
        try await api.setInList(change.uid, list: id, member: change.before)
        await load()
    }
}

extension API {
    /// Who may belong to a list, one at a time. What the owner answers can be taken back.
    @MainActor
    public func suggestionQueue(_ list: Int) -> Queue<ListSuggestions.Item> {
        Queue {
            let page = try await suggestions(list)
            return (page.items, page.total)
        }
    }

    /// The addresses nobody has, one at a time.
    @MainActor
    public func looseAddressQueue(_ list: Int) -> Queue<LooseAddresses.Item> {
        Queue {
            let page = try await looseAddresses(list)
            return (page.items, page.total)
        }
    }
}
