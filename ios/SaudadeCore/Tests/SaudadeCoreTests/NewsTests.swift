import Foundation
import Testing
@testable import SaudadeCore

@Suite("What is new", .timeLimit(.minutes(1)))
@MainActor struct NewsTests {
    private let examples = Examples(folder: Files.contract).api

    @Test func theExamplesHaveEachPeriod() async throws {
        let store = NewsStore(api: examples)
        await store.load()
        let visit = try #require(store.page.value)
        #expect(visit.isFirstVisit && !visit.isEmpty && visit.since != nil)
        #expect(visit.people.items.contains { $0.hasTalked && !$0.channels.isEmpty } && visit.people.items.contains { !$0.hasTalked && !$0.sources.isEmpty })
        let season = try await examples.news(.season)
        #expect(season.conversations.total > visit.conversations.total && season.conversations.hasMore)
        #expect(season.conversations.items.contains { ($0.yearsOfSilence ?? 0) > 0 } && !season.groups.items.isEmpty)
    }

    @Test func theNextOnesComeAfterTheFirst() async throws {
        let store = NewsStore(api: API(pauses: []) { request in
            switch request.items.first(where: { $0.name == "people_offset" })?.value {
            case nil: news(1...3, of: 5)
            case "3": news(3...5, of: 5)        // one moved down meanwhile
            case let other?: throw Failure.refused(text: "asked from \(other)", code: "")
            }
        })
        await store.load()
        await store.more(.conversations)
        await store.more(.people)
        let people = try #require(store.page.value).people
        #expect(people.items.map(\.id) == ["p1", "p2", "p3", "p4", "p5"] && !people.hasMore)
        await store.load()
        async let first: Void = store.more(.people)
        async let second: Void = store.more(.people)
        _ = await (first, second)
        #expect(store.page.value?.people.items.count == 5, "asked twice at once, added once")
    }

    /// Looking at somebody and coming back must not empty the list; leaving for good must.
    @Test func leavingMarksAndComingBackPutsItAgain() async throws {
        let sent = Sent()
        let store = NewsStore(api: API(pauses: []) { request in
            guard request.method == .post else { return news(1...1, of: 1) }
            await sent.add(try JSONDecoder().decode([String: JSONValue].self, from: request.body ?? Data()))
            return json(#"{"ok": true, "previous_seen": 40}"#)
        })
        store.leave()
        await store.settled()
        #expect(await sent.bodies.isEmpty, "nothing was shown yet")
        await store.load()
        store.leave()
        store.comeBack()
        store.leave()
        await store.settled()
        #expect(await sent.bodies == [["at": .whole(100)], ["restore": .whole(40)], ["at": .whole(100)]], "each in its turn")
        store.comeBack()
        let change = try await store.markSeen()
        store.leave()
        await store.settled()
        #expect(await sent.bodies.count == 5, "they said it already")
        try await store.takeBack(change)
        #expect(await sent.bodies.last == ["restore": .whole(40)])
    }
}

private func news(_ people: ClosedRange<Int>, of total: Int) -> Response {
    let items = people.map { #"{"uid": "p\#($0)", "proof": "conversa"}"# }.joined(separator: ", ")
    return json(#"{"now": 100, "new_people": {"items": [\#(items)], "total": \#(total)}, "conversations": {"items": [], "total": 0}, "groups": {"items": [], "total": 0}}"#)
}
