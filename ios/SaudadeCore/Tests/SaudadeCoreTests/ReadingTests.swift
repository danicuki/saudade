import Foundation
import Testing
@testable import SaudadeCore

func read<T: Decodable>(_ type: T.Type, _ text: String) throws -> T { try JSONDecoder().decode(type, from: Data(text.utf8)) }

@Suite("Reading answers")
struct ReadingTests {
    @Test func missingNullNewAndChangedFieldsNeverBreakAScreen() throws {
        let row = try read(PersonRow.self, #"{"uid": "p1", "name": null, "today": "much", "peak": 12, "roles": [{"tag": "amigo"}, 7], "channels": "x", "new": {}}"#)
        #expect(row.uid == "p1" && row.name.isEmpty && row.today == nil && row.peak == 12)
        #expect(row.roles.map(\.tag) == ["amigo"] && row.channels.isEmpty && row.band == .none)
        #expect(try read(Home.self, "{}").isEmpty)
        #expect(try read(Person.self, "{}").said.life.isEmpty)
        #expect(try read(PeoplePage.self, #"{"total": 3.0}"#).total == 3)
    }

    @Test func aTextReadyOrToTranslate() throws {
        let catalog = try read(Catalog.self, #"{"lang": "en", "catalog": {"Olá, {name}": "Hello, {name}", "{n} mês|{n} meses": {"one": "{n} month", "other": "{n} months"}, "círculo\u0004perto": "near"}}"#)
        func text(_ source: String) throws -> String { try read(ServerText.self, source).text(catalog) }
        #expect(try text(#""as it is {name}""#) == "as it is {name}")
        #expect(try text(#"{"k": "Olá, {name}", "a": {"name": "{n} {x"}}"#) == "Hello, {n} {x")
        #expect(try text(#"{"k": ["{n} mês", "{n} meses"], "a": {"n": 1}}"#) == "1 month")
        #expect(try text(#"{"k": ["{n} mês", "{n} meses"], "a": {"n": 4}}"#) == "4 months")
        #expect(try text(#"{"k": "Olá, {name}", "a": {"name": {"k": "círculo\u0004perto"}}}"#) == "Hello, near")
        #expect(try text(#"{"k": "sem {coisa}", "a": {}}"#) == "sem {coisa}")
        #expect(try read(ServerText.self, #"{"k": "círculo\u0004longe"}"#).text() == "longe")
    }

    @Test func whatUndoesAnActionGoesBackUntouched() throws {
        let source = #"[{"uid":"p1","value":false,"rows":[{"identity_id":1,"reason":null,"at":1798839694}],"p":0.5}]"#
        let value = try read([JSONValue].self, source)
        #expect(try read([JSONValue].self, String(decoding: JSONEncoder().encode(value), as: UTF8.self)) == value)
    }

    @Test func wordsOfASearchAreEscapedWhole() {
        #expect(Request(get: "/a", [("q", "a&b=c +ç"), ("x", "1")]).target == "/a?q=a%26b%3Dc%20%2B%C3%A7&x=1")
    }
}

@Suite("Questions and refusals", .timeLimit(.minutes(1)))
struct APITests {
    @Test func aBusyComputerIsAskedAgain() async throws {
        let transport = FakeTransport { _, _, _ in json(503, #"{"error": "busy", "code": "busy"}"#) }
        let api = API(pauses: [.milliseconds(1), .milliseconds(1)]) { try await transport.send($0, to: home, token: nil, language: "en") }
        await #expect(throws: Failure.busy) { try await api.home() }
        #expect(transport.asked.count == 3)
    }

    @Test func refusalsAndPartsNotReady() async throws {
        func api(_ response: Response) -> API { API(pauses: []) { _ in response } }
        await #expect(throws: Failure.refused(text: "no", code: "invalid_name")) {
            try await api(json(400, #"{"error": "no", "code": "invalid_name"}"#)).rename("p1", to: "x")
        }
        await #expect(throws: Failure.refused(text: "another job", code: "busy")) { try await api(json(400, #"{"error": "another job", "code": "busy"}"#)).home() }
        await #expect(throws: Failure.unavailable) { try await api(json(#"{"available": false}"#)).reconnections() }
        await #expect(throws: Failure.unreadable) { try await api(json("<html>")).home() }
        await #expect(throws: Failure.refused(text: "", code: "")) { try await api(json(500, "oops")).home() }
    }
}

/// Every screen of the thin slice opens on the kept answers.
@Suite("The examples")
struct ExampleTests {
    let api = Examples(folder: Files.contract).api

    @Test func homeAndThisDay() async throws {
        let counts = try await api.home()
        #expect(counts.people.total > 100 && counts.people.close > 0 && !counts.isEmpty)
        let people = try await api.reconnections().items
        #expect(!people.isEmpty && people.allSatisfy { !$0.name.isEmpty && !$0.reasons.isEmpty && $0.reach?.url != nil })
        let day = try await api.thisDay("2026-03-09", minutesFromUTC: -180)
        #expect(!day.years.isEmpty && day.years.allSatisfy { !$0.people.isEmpty })
        #expect(try await !api.uncertainRoles().items.isEmpty)
    }

    @Test func everyPersonOfAListOpens() async throws {
        let rows = try await api.people(PeopleQuery()).rows
        #expect(rows.count == 30)
        var uids = Set(rows.map(\.uid))
        uids.formUnion(try await api.reconnections().items.map(\.uid))
        uids.formUnion(try await api.uncertainRoles().items.map(\.uid))
        uids.formUnion(try await api.thisDay("", minutesFromUTC: 0).years.flatMap(\.people).map(\.uid))
        for uid in uids {
            let person = try await api.person(uid)
            #expect(person.uid == uid && !person.name.isEmpty)
            #expect(try await api.preview(uid).items.count <= 20)
            if person.hasPhoto { #expect(try await api.photo(uid).count > 100) }
        }
    }

    @Test func aPersonIsComplete() async throws {
        let uid = try #require(try await api.people(PeopleQuery()).rows.first?.uid)
        let person = try await api.person(uid)
        #expect(person.closeness?.today != nil && (person.rhythm?.curve.count ?? 0) > 3 && !person.timeline.isEmpty)
        #expect(!person.reach.isEmpty && !person.identities.isEmpty && !person.roles.isEmpty)
        #expect(person.said.life.count == 3 && person.story?.paragraphs.isEmpty == false)
        #expect(try await !api.proof(uid, key: "k1").messages.isEmpty)
    }

    @Test func searchingAndSavingNothing() async throws {
        let first = try #require(try await api.people(PeopleQuery()).rows.first)
        var query = PeopleQuery()
        query.words = first.name.uppercased()
        #expect(try await api.people(query).rows.map(\.uid) == [first.uid])
        query.words = "zzzz"
        #expect(try await api.people(query).total == 0)
        await #expect(throws: Failure.refused(text: "", code: Examples.readOnly)) { try await api.rename(first.uid, to: "x") }
        await #expect(throws: Failure.refused(text: "", code: Examples.leftOut)) { try await api.person("nobody") }
    }
}
