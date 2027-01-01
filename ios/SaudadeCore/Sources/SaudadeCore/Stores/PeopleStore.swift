import Foundation

/// The list of people.
public typealias PeopleStore = SearchStore<PeopleQuery>

extension PeopleQuery: Search {
    public func ask(_ api: API, page: Int) async throws -> PeoplePage { try await api.people(self, page: page) }
}

extension PeoplePage: PageOfRows {}

extension SearchStore where Query == PeopleQuery {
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
