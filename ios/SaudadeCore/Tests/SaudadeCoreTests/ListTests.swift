import Foundation
import Testing
@testable import SaudadeCore

@Suite("The owner's lists", .timeLimit(.minutes(1)))
@MainActor struct ListTests {
    private let examples = Examples(folder: Files.contract).api

    @Test func theExamplesHaveListsWithSuggestionsAndAddresses() async throws {
        let lists = try await examples.lists()
        #expect(lists.count == 2 && lists.allSatisfy { !$0.words.isEmpty && $0.count > 0 })
        for list in lists {
            let page = try await examples.list(list.id)
            #expect(page.list == list && page.people.count == list.count)
            let who = try await examples.suggestions(list.id)
            #expect(who.items.count == who.total)
            let first = try #require(who.items.first)
            let said = try await examples.evidence(list.id, of: first.id)
            #expect(said.total == first.mentions && said.items.allSatisfy { !$0.word.isEmpty && $0.time > 0 })
        }
        let list = try #require(lists.first { $0.unmatched > 0 })
        let loose = try await examples.looseAddresses(list.id)
        #expect(loose.items.count == list.unmatched && loose.items.contains { !$0.candidates.isEmpty && $0.canLink })
        #expect(try await examples.looseAddresses(list.id, aside: true).items.count == 1)
    }

    /// The owner can have said no before: taking the answer back puts that no again.
    @Test func takingBackPutsWhatWasSaidBefore() async throws {
        let transport = FakeTransport { request, _, _ in
            guard request.method == .post else { return json(#"{"id": 3, "name": "Rowing", "n": 1, "rows": [{"uid": "p1", "name": "Zoe Hale"}]}"#) }
            return json(#"{"list_id": 3, "uid": "p2", "member": true, "before": false}"#)
        }
        let store = ListStore(api: API(pauses: []) { try await transport.send($0, to: home, token: nil, language: "en") }, id: 3)
        let change = try await store.set("p1", member: true)
        #expect(change.uid == "p2" && change.before == false)
        #expect(store.page.value?.list.name == "Rowing" && store.page.value?.people.map(\.uid) == ["p1"])
        transport.become { request, _, _ in
            let sent = try JSONDecoder().decode([String: JSONValue].self, from: request.body ?? Data("{}".utf8))
            if request.method == .post { #expect(sent == ["uid": .text("p2"), "member": .bool(false)]) }
            return json(#"{"id": 3, "uid": "p2", "before": true, "rows": []}"#)
        }
        try await store.takeBack(change)
        #expect(store.page.value?.people.isEmpty == true)
    }

    @Test func aNewAnswerHasNothingBefore() async throws {
        let change = try JSONDecoder().decode(MemberChange.self, from: Data(#"{"uid": "p2", "before": null}"#.utf8))
        #expect(change.before == nil)
    }
}
