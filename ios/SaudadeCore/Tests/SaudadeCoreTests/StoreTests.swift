import Foundation
import Testing
@testable import SaudadeCore

/// The queries asked, and answers that can be held back.
actor Desk {
    private(set) var asked: [String] = []
    func note(_ target: String) { asked.append(target) }
}

func page(_ names: [String], total: Int? = nil, page: Int = 1) -> Response {
    let rows = names.map { #"{"uid": "\#($0)", "name": "\#($0)", "circle": "proximos"}"# }.joined(separator: ",")
    return json(#"{"total": \#(total ?? names.count), "page": \#(page), "rows": [\#(rows)]}"#)
}

@Suite("The list of people", .timeLimit(.minutes(1)))
@MainActor struct PeopleStoreTests {
    @Test func typingAsksOnceAndLateAnswersNeverLand() async throws {
        let desk = Desk()
        let api = API(pauses: []) { request in
            await desk.note(request.target)
            let words = request.items.first { $0.name == "q" }?.value ?? "all"
            if words == "all" { try await Task.sleep(for: .milliseconds(200)) }   // slow: overtaken by the words
            return page([words])
        }
        let store = PeopleStore(api: api, query: PeopleQuery(), typingRest: .milliseconds(40))
        let first = Task { await store.reload() }
        try await Task.sleep(for: .milliseconds(30))
        for words in ["a", "an", "ana"] { store.query.words = words }
        #expect(store.isLoading)
        try await Task.sleep(for: .milliseconds(400))
        await first.value
        #expect(store.rows.map(\.name) == ["ana"] && !store.isLoading && store.failure == nil)
        #expect(await desk.asked.filter { $0.contains("q=") }.count == 1)
    }

    @Test func theNextPageFollowsWithoutRepeating() async throws {
        let api = API(pauses: []) { request in
            request.items.contains { $0.name == "page" && $0.value == "2" } ? page(["b", "c"], total: 3, page: 2) : page(["a", "b"], total: 3)
        }
        let store = PeopleStore(api: api, query: PeopleQuery())
        await store.loadIfNeeded()
        #expect(store.hasMore)
        store.loadMore()
        #expect(store.isLoadingMore)
        try await Task.sleep(for: .milliseconds(100))
        #expect(store.rows.map(\.name) == ["a", "b", "c"] && !store.hasMore && !store.isLoadingMore)
    }

    @Test func aFailureKeepsWhatWasShown() async throws {
        let transport = FakeTransport { _, _, _ in page(["a"]) }
        let store = PeopleStore(api: API(pauses: []) { try await transport.send($0, to: home, token: nil, language: "en") }, query: PeopleQuery())
        await store.reload()
        transport.become { _, _, _ in throw Failure.unreachable }
        await store.reload()
        #expect(store.rows.count == 1 && store.failure == .unreachable && !store.isLoading)
    }

    @Test func anActionShowsInTheRowAndACompanyLeaves() async throws {
        let transport = FakeTransport { request, _, _ in
            guard request.method == .post else { return page(["a", "b"]) }
            let body = String(decoding: request.body ?? Data(), as: UTF8.self)
            return body.contains("organizacao")
                ? json(#"{"count": 1, "updated": [{"uid": "b", "kind": "organizacao"}], "undo": [{"uid": "b"}]}"#)
                : json(#"{"count": 1, "updated": [{"uid": "a", "kind": "pessoa", "dnc": true, "dnc_owner": true}], "undo": [{"uid": "a"}]}"#)
        }
        let store = PeopleStore(api: API(pauses: []) { try await transport.send($0, to: home, token: nil, language: "en") }, query: PeopleQuery())
        await store.reload()
        #expect(try await store.act(.keepOut(true), on: "a").count == 1)
        #expect(store.rows[0].keptOut && !store.rows[0].keptOutByRule)
        _ = try await store.act(.company, on: "b")
        #expect(store.rows.map(\.uid) == ["a"] && store.total == 1)
    }

    @Test func filtersAreCounted() {
        var query = PeopleQuery()
        query.words = "ana"
        #expect(query.filterCount == 0)
        query.circle = "proximos"
        query.list = 3
        #expect(query.filterCount == 2 && query.unfiltered.filterCount == 0 && query.unfiltered.words == "ana")
    }
}

@Suite("Home", .timeLimit(.minutes(1)))
@MainActor struct HomeStoreTests {
    @Test func theDayIsThePhonesOwn() throws {
        let date = Date(timeIntervalSince1970: 1_767_229_200)   // 2026-01-01 01:00 UTC
        #expect(Day(date, try #require(TimeZone(secondsFromGMT: -3 * 3600))).text == "2025-12-31")
        #expect(Day(date, try #require(TimeZone(secondsFromGMT: 0))).text == "2026-01-01")
    }

    @Test func aDayIsReadAndCounted() throws {
        let day = try #require(Day("2026-03-01 10:22"))
        #expect(day.text == "2026-03-01")
        #expect(Day("2026-02-27")?.days(to: day) == 2)
        #expect(Day("2026") == nil && Day(nil) == nil && Day("2026-13-01") == nil)
    }

    @Test func eachPartFailsAlone() async {
        let store = HomeStore(api: API(pauses: []) { request in
            guard request.path != "/api/home/reconnect" else { throw Failure.unreachable }
            return json(#"{"people": {"total": 2}}"#)
        })
        await store.load()
        #expect(store.home.value?.people.total == 2 && store.home.failure == nil && store.reconnections.failure == .unreachable)
    }
}

@Suite("The form of a person", .timeLimit(.minutes(1)))
@MainActor struct PersonEditTests {
    func person(_ web: String, roles: String = "[]") throws -> Person {
        try read(Person.self, #"{"uid": "p1", "name": "Ana", "roles": \#(roles), "web": \#(web)}"#)
    }

    @Test func onlyWhatChangedIsSaved() async throws {
        let desk = Desk()
        let api = API(pauses: []) { request in
            await desk.note("\(request.path) \(String(decoding: request.body ?? Data(), as: UTF8.self))")
            return json(#"{"uid": "p1", "name": "Ana"}"#)
        }
        let person = try person(#"{"owner_said": {"roles": {"amigo": "atual"}, "note": "n"}, "place": {"label": "Lisbon"}, "gender": {"gender": "f"}}"#)
        var edit = PersonEdit(person)
        #expect(!edit.hasChanges && edit.roles == [.friend: true] && !edit.rolesAreGuess)
        edit.name = "  Ana  "
        #expect(!edit.hasChanges)
        edit.place = ""
        edit.note = "new"
        try await PersonStore(uid: "p1", api: api).save(edit)
        #expect(await desk.asked == [#"/api/person/p1/place {"clear":true}"#, #"/api/person/p1/note {"note":"new"}"#, "/api/person/p1 "])
    }

    @Test func theGuessWaitsToBeConfirmed() throws {
        var edit = PersonEdit(try person("{}", roles: #"[{"tag": "colega", "source": "model", "when": "passado"}, {"tag": "amigo", "source": "estimado"}]"#))
        #expect(edit.roles == [.colleague: false] && edit.rolesAreGuess && !edit.hasChanges)
        edit.confirmsRoles = true
        #expect(edit.hasChanges)
    }

    @Test func thePageFollowsAPersonWhoWasJoined() async {
        let store = PersonStore(uid: "old", api: API(pauses: []) { _ in json(#"{"uid": "new", "name": "Ana"}"#) })
        await store.load()
        #expect(store.uid == "new")
    }
}
