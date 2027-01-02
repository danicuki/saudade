import Foundation
import Testing
@testable import SaudadeCore

/// Who is who: joining, separating, "this is me", and the addresses of a person.
@Suite("Who is who", .timeLimit(.minutes(1)))
@MainActor struct IdentityTests {
    private nonisolated static let pending = #"{"uid": "p1", "name": "Ana", "web": {"can_split": true, "pending_apart": 0, "pending_join": [{"uid": "p2", "name": "Ana S"}]}}"#
    private nonisolated static let plain = #"{"uid": "p1", "name": "Ana", "web": {"can_split": true}}"#

    /// The same text whatever the order of the keys.
    private nonisolated static func sorted(_ body: Data) -> String {
        let (reader, writer) = (JSONDecoder(), JSONEncoder())
        writer.outputFormatting = .sortedKeys
        return (try? writer.encode(reader.decode(JSONValue.self, from: body))).map { String(decoding: $0, as: UTF8.self) } ?? ""
    }

    /// A computer that keeps one join, as the real one does, and notes what it is told.
    private actor Desk {
        private(set) var told: [String] = []
        private var joins = 0
        private var jobs: [String]
        private let trouble: String?

        init(jobs: [String] = [], trouble: String? = nil) { (self.jobs, self.trouble) = (jobs, trouble) }

        func answer(_ request: Request) -> Response {
            let path = request.path
            if request.method == .post {
                told.append("\(path) \(IdentityTests.sorted(request.body ?? Data()))")
                if let trouble { return json(400, trouble) }
            }
            switch path {
            case "/api/person/p1/join":
                joins += 1
                return json(#"{"ok": true, "undo": [[\#(joins), 9, null, null]]}"#)
            case "/api/review/undo":
                joins -= 1
                return json("{}")
            case "/api/people/rebuild":
                joins = 0
                return json(#"{"job": "a1"}"#)
            case "/api/person/p1/story": return json(#"{"job": "a1"}"#)
            case "/api/person/p1/this-is-me": return json(#"{"emails": 2, "others": 1}"#)
            case "/api/jobs/a1": return json(jobs.count > 1 ? jobs.removeFirst() : jobs.first ?? #"{"id": "a1", "status": "done"}"#)
            case "/api/jobs/current": return json(#"{"job": null}"#)
            case "/api/person/p1": return json(joins > 0 ? IdentityTests.pending : IdentityTests.plain)
            default: return json("{}")
            }
        }
    }

    private func store(_ desk: Desk) -> PersonStore {
        PersonStore(uid: "p1", api: API(pauses: []) { await desk.answer($0) }, pause: .milliseconds(5))
    }

    private func end(_ work: MapWork) async throws {
        while work.isRunning { try await Task.sleep(for: .milliseconds(5)) }
    }

    @Test func aJoinWaitsAndCanBeTakenBack() async throws {
        let desk = Desk()
        let store = store(desk)
        await store.load()
        #expect(store.person.value?.said.isPending == false && !store.canTakeBack)
        try await store.join(with: "p2")
        try await store.join(with: "p3")
        #expect(store.person.value?.said.pendingJoins.map(\.name) == ["Ana S"] && store.canTakeBack)
        try await store.takeBack()
        #expect(store.canTakeBack)
        try await store.takeBack()
        #expect(store.person.value?.said.isPending == false && !store.canTakeBack)
        try await store.takeBack()      // nothing left: nothing is asked
        #expect(await desk.told == [#"/api/person/p1/join {"other":"p2"}"#, #"/api/person/p1/join {"other":"p3"}"#,
                                    #"/api/review/undo {"pairs":[[2,9,null,null]]}"#, #"/api/review/undo {"pairs":[[1,9,null,null]]}"#])
    }

    @Test func applyingPutsBothPeopleTogetherAndEndsTheWayBack() async throws {
        let desk = Desk()
        let store = store(desk)
        try await store.join(with: "p2")
        try await store.applyPending()
        #expect(!store.canTakeBack)
        try await end(store.work)
        while store.person.value?.said.isPending == true { try await Task.sleep(for: .milliseconds(5)) }
        #expect(await desk.told.last == #"/api/people/rebuild {"uids":["p1","p2"]}"#)
    }

    @Test func aRefusedJoinLeavesNothingToTakeBack() async throws {
        let store = store(Desk(trouble: #"{"error": "shared", "code": "shared_identity"}"#))
        await #expect(throws: Failure.refused(text: "shared", code: "shared_identity")) { try await store.join(with: "p2") }
        #expect(!store.canTakeBack)
    }

    @Test func thisIsMeReadsTheOwnerAgain() async throws {
        let desk = Desk()
        let store = store(desk)
        try await store.becomeMe()
        try await end(store.work)
        #expect(await desk.told == ["/api/person/p1/this-is-me {}", #"/api/people/rebuild {"identify":true,"uids":["p1"]}"#])
    }

    @Test func atLeastOneAddressStays() throws {
        let person = try read(Person.self, #"{"uid": "p1", "identities": [{"kind": "email", "value": "ana@mail.example"}, {"kind": "whatsapp", "value": "1"}]}"#)
        var separation = Separation(person.identities)
        #expect(!separation.isReady)
        separation.toggle(person.identities[1])
        #expect(separation.isReady && separation.leaving.map(\.value) == ["1"])
        separation.toggle(person.identities[0])
        #expect(!separation.isReady)
        separation.toggle(person.identities[1])
        #expect(separation.isReady && separation.leaving.map(\.value) == ["ana@mail.example"])
    }

    @Test func theWordOnAnAddressAndItsWayBack() async throws {
        let desk = Desk()
        let api = API(pauses: []) { await desk.answer($0) }
        for works in [true, false, nil] { try await api.say(email: "ana@mail.example", of: "p1", works: works) }
        #expect(await desk.told == [#""ok""#, #""morto""#, "null"].map { #"/api/person/p1/email {"email":"ana@mail.example","verdict":\#($0)}"# })
    }

    @Test func anAddressOfSomebodyElseSaysWhose() async throws {
        let store = store(Desk(trouble: #"{"error": "on another page", "code": "email_on_other_person", "other": {"uid": "p2", "name": "Bia"}}"#))
        await #expect(throws: Failure.onAnotherPage(text: "on another page", PersonLink(uid: "p2", name: "Bia"))) {
            try await store.change { try await $0.addEmail("bia@mail.example", to: $1) }
        }
    }

    @Test(arguments: [(1, false), (0, true)]) func theStoryIsWrittenOrStays(stories: Int, stayed: Bool) async throws {
        let store = store(Desk(jobs: [#"{"id": "a1", "status": "running"}"#, #"{"id": "a1", "status": "done", "result": {"stories": \#(stories)}}"#]))
        try await store.writeStory()
        #expect(store.work.isRunning && store.unwritten == nil)
        try await end(store.work)
        while store.person.value == nil { try await Task.sleep(for: .milliseconds(5)) }
        #expect(store.unwritten == (stayed ? .story : nil) && store.work.outcome == (stayed ? .failed("") : .done(nil)))
    }

    /// The work names all the topics: whether these changed is seen on the page.
    @Test(arguments: [(0, false), (2, true)]) func theTopicsAreNamedAgainOrStay(left: Int, stayed: Bool) async throws {
        let count = Count()
        let store = PersonStore(uid: "p1", api: API(pauses: []) { request in
            switch request.path {
            case "/api/topics/rewrite": return json(#"{"job": "a1"}"#)
            case "/api/jobs/a1": return json(#"{"id": "a1", "status": "done", "result": {}}"#)
            case "/api/person/p1": return json(#"{"uid": "p1", "web": {"topics_other_language": \#(await count.one(request.path) == 1 ? 2 : left)}}"#)
            default: return json("{}")
            }
        }, pause: .milliseconds(5))
        await store.load()
        try await store.rewriteTopics()
        try await end(store.work)
        while await count.of("/api/person/p1") < 2 || (stayed && store.unwritten == nil) { try await Task.sleep(for: .milliseconds(5)) }
        #expect(store.unwritten == (stayed ? .topics : nil))
    }

    @Test func whatWasMarkedWrongIsKeptApart() throws {
        let person = try read(Person.self, #"""
        {"uid": "p1", "facts": [{"field": "bio", "value": "typed", "source": "owner", "ref": "f2", "verdict": "errado"}, {"field": "city", "value": "x"}], "topics": [{"label": "boats", "ref": "t1", "verdict": "errado"}, {"label": "tea", "ref": "t2"}],
         "web": {"wrong_facts": [{"field": "job", "value": "baker", "source": "x", "ref": "f1", "verdict": "errado"}],
                 "life": [{"key": "l1", "text": "moved", "wrong": true}, {"key": "l2", "text": "stayed"}]}}
        """#)
        #expect(person.wrongTopics.map(\.label) == ["boats"] && person.wrongFacts.map(\.value) == ["baker", "typed"] && person.wrongLife.map(\.key) == ["l1"])
        #expect(person.markedWrong == 4)
    }

    @Test func onlyAWorkOfThisPageIsFollowed() async throws {
        for (job, follows) in [(#"{"kind": "story", "uid": "p1"}"#, true), (#"{"kind": "story", "uid": "p2"}"#, false), (#"{"kind": "rebuild"}"#, false)] {
            let store = PersonStore(uid: "p1", api: API(pauses: []) { request in
                request.path.hasPrefix("/api/jobs") ? json(request.path.hasSuffix("current") ? #"{"job": {"id": "a1", "status": "running", "meta": \#(job)}}"# : #"{"id": "a1", "status": "running"}"#)
                    : json(IdentityTests.plain)
            }, pause: .milliseconds(5))
            await store.load()
            #expect(store.work.isRunning == follows)
        }
    }

    @Test func theExamplesHaveWhatWaits() async throws {
        let person = try read(Person.self, IdentityTests.pending)
        #expect(person.said.canSplit && person.said.pendingSplits == 0 && person.said.pendingJoins.first?.uid == "p2")
        let examples = Examples(folder: Files.contract).api
        let first = try #require(try await examples.people(PeopleQuery()).rows.first)
        await #expect(throws: Failure.refused(text: "", code: Examples.readOnly)) { _ = try await examples.join(first.uid, with: "x") }
    }
}
