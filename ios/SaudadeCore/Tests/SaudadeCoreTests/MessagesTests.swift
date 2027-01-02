import Foundation
import Testing
@testable import SaudadeCore

@Suite("Messages", .timeLimit(.minutes(1)))
@MainActor struct MessagesTests {
    let examples = Examples(folder: Files.contract).api

    /// A conversation of twelve messages, one a minute, which answers in parts of four.
    private func computer(_ desk: Desk = Desk()) -> API {
        API(pauses: []) { request in
            await desk.note(request.target)
            let asked = Dictionary(request.items.map { ($0.name, $0.value) }) { $1 }
            func place(_ cursor: String?) -> Int? { cursor.flatMap { Int($0.prefix { $0 != ":" }) }.map { $0 / 60 } }
            let first = if let before = place(asked["before"]) { max(1, before - 4) }
                else if let after = place(asked["after"]) { after + 1 }
                else if let around = place(asked["around"]) { max(1, around - 1) }
                else if asked["q"] != nil { 2 }
                else { 9 }
            let end = place(asked["before"]).map { $0 - 1 } ?? min(12, first + 3)
            let messages = (first...end).map { #"{"id": \#($0), "ts": \#($0 * 60), "from_me": false, "kind": "text", "text": "message \#($0)"}"# }
            let found = asked["q"] == nil ? "" : #""matches": [{"id": 3, "ts": 180}, {"id": 11, "ts": 660}], "total_matches": 2, "focus_id": \#(asked["around"].map { String($0.split(separator: ":")[1]) } ?? "3"),"#
            return json("""
                {"id": "chat:1", "source": "signal", "title": "Ana Example", "total": 12, \(found)
                 "prev_cursor": \(first > 1 ? "\"\(first * 60):\(first)\"" : "null"), "next_cursor": \(end < 12 ? "\"\(end * 60):\(end)\"" : "null"),
                 "messages": [\(messages.joined(separator: ","))]}
                """)
        }
    }

    private func settled(_ store: ConversationStore) async throws {
        while store.isLoading || store.isLoadingEarlier || store.isLoadingLater { try await Task.sleep(for: .milliseconds(5)) }
    }

    @Test func itOpensAtTheEndAndGrowsBothWays() async throws {
        let store = ConversationStore(id: "chat:1", api: computer())
        await store.openIfNeeded()
        #expect(store.messages.map(\.id) == [9, 10, 11, 12] && store.startsAtEnd && store.visible == nil)
        store.visible = 11      // the person scrolls
        #expect(store.hasEarlier && !store.hasLater && !store.isSeeking)
        store.loadEarlier()
        #expect(store.isLoadingEarlier)
        try await settled(store)
        #expect(store.messages.map(\.id) == Array(5...12) && store.visible == 11 && store.turn == 1, "the place on the screen stays")
        store.loadEarlier()
        try await settled(store)
        #expect(store.messages.count == 12 && !store.hasEarlier)
        store.loadEarlier()
        #expect(!store.isLoadingEarlier)
    }

    /// The screen draws every message it has, so the far end is let go, and it is there on the way back.
    @Test func itKeepsOnlyWhatIsAroundThePerson() async throws {
        let store = ConversationStore(id: "chat:1", api: computer(), most: 6)
        await store.open()
        store.loadEarlier()
        try await settled(store)
        #expect(store.messages.map(\.id) == Array(5...10) && store.hasEarlier && store.hasLater)
        store.loadEarlier()
        try await settled(store)
        #expect(store.messages.map(\.id) == Array(1...6) && !store.hasEarlier && store.hasLater)
        store.loadLater()
        try await settled(store)
        #expect(store.messages.map(\.id) == Array(5...10) && store.hasEarlier && store.hasLater)
        store.loadLater()
        try await settled(store)
        #expect(store.messages.map(\.id) == Array(7...12) && store.hasEarlier && !store.hasLater)
    }

    /// Nothing in the middle of the screen asks for nothing: it is how a conversation opens.
    @Test func onlyAMessageOnTheScreenAsksForMore() async throws {
        let desk = Desk()
        let store = ConversationStore(id: "chat:1", api: computer(desk))
        await store.open()
        store.visible = nil
        #expect(await desk.asked.count == 1)
        store.visible = 9
        try await settled(store)
        store.visible = nil
        try await settled(store)
        #expect(await desk.asked.count == 2 && store.messages.count == 8)
    }

    @Test func stepsThroughWhatWasFound() async throws {
        let desk = Desk()
        let store = ConversationStore(id: "chat:1", api: computer(desk), words: "message")
        await store.open()
        #expect(store.hitCount == 2 && store.hit == 0 && store.visible == 3 && store.isSeeking)
        store.step(1)   // far from here: another part of the conversation
        try await settled(store)
        #expect(store.hit == 1 && store.visible == 11 && store.messages.contains { $0.id == 11 } && store.hasEarlier)
        store.step(1)
        try await settled(store)
        #expect(store.hit == 0 && store.visible == 3)
        let before = await desk.asked.count
        store.step(-1)
        store.step(1)
        try await settled(store)
        #expect(store.visible == 3 && store.hit == 0)
        #expect(await desk.asked.count <= before + 2)
        store.words = ""
        try await settled(store)
        #expect(store.hits.isEmpty && store.messages.last?.id == 12 && !store.isSeeking)
    }

    @Test func itOpensAtAMoment() async throws {
        let store = ConversationStore(id: "chat:1", api: computer(), at: 290)   // a little before the fifth
        await store.open()
        #expect(store.visible == 5 && !store.startsAtEnd)
        store.loadLater()
        try await settled(store)
        #expect(store.messages.map(\.id) == Array(3...10) && store.hasLater)
    }

    @Test func aFailureKeepsWhatIsThere() async throws {
        let transport = FakeTransport { _, _, _ in json(#"{"id": "chat:1", "prev_cursor": "60:1", "messages": [{"id": 2, "ts": 120}]}"#) }
        let store = ConversationStore(id: "chat:1", api: API(pauses: []) { try await transport.send($0, to: home, token: nil, language: "en") })
        await store.open()
        transport.become { _, _, _ in throw Failure.unreachable }
        store.loadEarlier()
        try await settled(store)
        #expect(store.messages.count == 1 && store.failure == .unreachable && store.hasEarlier && !store.isLoadingEarlier)
    }

    @Test func theFiltersAreTheServersOwn() {
        var query = MessagesQuery(person: "p1")
        #expect(query.filterCount == 0)
        (query.channels, query.way, query.groups, query.voice) = (["signal", "email"], .sent, .without, .audio)
        (query.from, query.to, query.words) = (2011, 2015, " bread ")
        #expect(query.filterCount == 5)
        #expect(query.items(page: 1, size: 50).map { "\($0.0)=\($0.1)" } == [
            "q=bread", "source=email,signal", "person=p1", "dir=enviadas", "groups=excluir", "voice=audio", "from=2011", "to=2015", "page=1", "size=50"])
    }

    @Test func everyExampleOpens() async throws {
        let page = try await examples.conversations(MessagesQuery())
        #expect(page.rows.count == 30 && page.total >= 30 && page.channels["whatsapp"] ?? 0 > 0 && page.voice.any)
        for row in page.rows {
            let conversation = try await examples.conversation(row.id, ConversationPart())
            #expect(conversation.id == row.id && !conversation.messages.isEmpty)
        }
        await #expect(throws: Failure.refused(text: "", code: Examples.leftOut)) { try await examples.conversation("chat:0", ConversationPart()) }

        var query = MessagesQuery()
        query.words = "Sunday"
        let found = try #require(try await examples.conversations(query).rows.first)
        #expect(try await examples.conversation(found.id, ConversationPart(words: "Sunday")).hitCount > 0)
        let voices = try await examples.conversation(found.id, ConversationPart()).messages.filter(\.isVoice)
        #expect(voices.contains { $0.playable != nil && $0.transcript != nil })
        #expect(voices.contains { $0.playable == nil && $0.transcript != nil } && voices.contains { $0.transcript == nil })
        #expect(try await examples.voice(try #require(voices.compactMap(\.playable).first)).prefix(4) == Data("caff".utf8))
        #expect(try await examples.conversations(MessagesQuery(person: "nobody")).rows.isEmpty)
    }
}
