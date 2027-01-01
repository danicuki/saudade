import Foundation
import Testing
@testable import SaudadeCore

/// What is kept on the phone between two openings of the app.
final class Notebook: @unchecked Sendable {
    private let lock = NSLock()
    private var kept: [String]
    init(_ kept: [String] = []) { self.kept = kept }
    var ids: [String] { lock.withLock { kept } }
    var memory: AskStore.Memory { .init(load: { self.ids }, save: { ids in self.lock.withLock { self.kept = ids } }) }
}

@Suite("Ask", .timeLimit(.minutes(1)))
@MainActor struct AskTests {
    let examples = Examples(folder: Files.contract).api

    private func until(_ done: () -> Bool) async throws {
        while !done() { try await Task.sleep(for: .milliseconds(5)) }
    }

    private func job(_ status: String, _ more: String = "") -> Response {
        json(#"{"id": "1f", "status": "\#(status)", "done": 1, "total": 4\#(more)}"#)
    }

    private func store(_ transport: FakeTransport, _ notebook: Notebook = Notebook()) -> AskStore {
        AskStore(api: API(pauses: []) { try await transport.send($0, to: home, token: nil, language: "en") }, memory: notebook.memory, pause: .milliseconds(5))
    }

    @Test func aQuestionIsFollowedToItsAnswer() async throws {
        let notebook = Notebook()
        let transport = FakeTransport { request, _, _ in request.method == .post ? json(#"{"job": "1f"}"#) : json(#"{"id": "1f", "status": "running", "done": 1, "total": 4}"#) }
        let store = store(transport, notebook)
        let one = try await store.ask(Question("Who baked the bread?"))
        #expect(notebook.ids == ["1f"] && one.isWaiting)
        try await until { one.progress == 0.25 }
        // Away from home for a moment: the question stays, and goes on by itself.
        transport.become { _, _, _ in throw Failure.unreachable }
        try await until { one.failure == .unreachable }
        #expect(one.isWaiting)
        transport.become { _, _, _ in json(#"{"id": "1f", "status": "done", "result": {"question": "Who baked the bread?", "found": true, "answer": "Ana did [1]."}}"#) }
        try await until { !one.isWaiting }
        #expect(one.answer?.text == "Ana did [1]." && one.failure == nil && one.trouble == nil)
    }

    @Test func questionsComeBackWhenTheAppOpensAgain() async throws {
        let notebook = Notebook(["1f", "2e", "3d"])
        let transport = FakeTransport { request, _, _ in
            switch request.path {
            case "/api/jobs/1f": json(#"{"id": "1f", "status": "done", "result": {"question": "Who?", "route": "pesquisa", "answer": "Ana."}}"#)
            case "/api/jobs/2e": json(404, #"{"code": "not_found", "error": "gone"}"#)
            default: json(#"{"id": "3d", "status": "running"}"#)
            }
        }
        let store = store(transport, notebook)
        await store.comeBack()
        #expect(store.asked.map(\.id) == ["1f", "3d"] && notebook.ids == ["1f", "3d"])
        #expect(store.asked[0].question == Question("Who?", deep: true) && store.asked[1].isWaiting && store.asked[1].question == nil)
        store.forget(store.asked[1])
        #expect(notebook.ids == ["1f"])
    }

    @Test func aPhoneOutOfReachForgetsNothing() async {
        let notebook = Notebook(["1f"])
        let transport = FakeTransport { _, _, _ in throw Failure.unreachable }
        let store = store(transport, notebook)
        await store.comeBack()
        #expect(store.asked.isEmpty && notebook.ids == ["1f"])
        transport.become { _, _, _ in json(#"{"id": "1f", "status": "done", "result": {"answer": "Ana."}}"#) }
        await store.comeBack()
        #expect(store.asked.first?.answer?.text == "Ana.")
    }

    @Test func aRefusalAndAFailureAreSaid() async throws {
        let transport = FakeTransport { request, _, _ in
            request.method == .post ? json(#"{"job": "1f"}"#) : json(#"{"id": "1f", "status": "error", "error": "no model"}"#)
        }
        let one = try await store(transport).ask(Question("Who baked it?"))
        try await until { !one.isWaiting }
        #expect(one.trouble == "no model" && one.answer == nil)
        let busy = store(FakeTransport { _, _, _ in json(400, #"{"code": "busy", "error": "something else runs"}"#) })
        await #expect(throws: (any Error).self) { try await busy.ask(Question("Who baked it?")) }
        #expect(busy.asked.isEmpty)
    }

    @Test func theOwnerSaysWhetherItIsRight() async throws {
        let transport = FakeTransport { request, _, _ in
            guard request.method == .post else { return json(#"{"id": "1f", "status": "done", "result": {"answer": "Ana."}}"#) }
            guard request.path == "/api/memory/verdict" else { return json(#"{"job": "1f"}"#) }
            return String(decoding: request.body ?? Data(), as: UTF8.self).contains("errado")
                ? json(#"{"status": "saved", "id": "v", "verdict": "errado", "expected": "Bia."}"#) : json(#"{"status": "removed", "id": "v", "verdict": null}"#)
        }
        let one = try await store(transport).ask(Question("Who baked it?"))
        try await until { !one.isWaiting }
        try await one.judge(right: false, expected: "Bia.")
        #expect(one.answer?.verdict?.isRight == false && one.answer?.verdict?.expected == "Bia.")
        try await one.judge(right: nil)
        #expect(one.answer?.verdict == nil && one.answer?.text == "Ana.")
    }

    @Test func theExamplesAnswerTheirQuestions() async throws {
        let store = AskStore(api: examples)
        let one = try await store.ask(Question("What did Jessica Elliott say about the cottage? "))
        try await until { !one.isWaiting }
        let answer = try #require(one.answer)
        #expect(answer.citations.count == 2 && answer.canGoDeeper && answer.body.contains("[1]"))
        let place = try #require(try await examples.conversation(of: answer.citations[0]))
        #expect(place.source == "email")
        let deep = try await store.ask(Question("What did Jessica Elliott say about the cottage?", deep: true))
        try await until { !deep.isWaiting }
        #expect(deep.answer?.isResearch == true && deep.answer?.data.path?.count == 3 && !(deep.answer?.body.contains("What I did not find") ?? true))
        for question in ["Com quem eu mais falei em 2020?", "Who have I not talked to for over a year?"] {
            let other = try await store.ask(Question(question))
            try await until { !other.isWaiting }
            #expect(other.answer?.found == true)
        }
        let close = PersonLink(uid: try #require(answer.person?.uid), name: "")
        let about = try await store.ask(Question("When did we first talk?", person: close))
        try await until { !about.isWaiting }
        #expect(about.answer?.person?.uid == close.uid && about.question?.person == close)
        await #expect(throws: Failure.refused(text: "", code: Examples.noAnswer)) { try await store.ask(Question("And what else?")) }
    }

    @Test func theIndexIsFollowedAlsoWhenTheComputerStartedIt() async throws {
        let running = #"{"id": "9a", "status": "running", "meta": {"kind": "memoria_index", "vectors": true, "passages_total": 200, "vectors_ready": 50}}"#
        let transport = FakeTransport { request, _, _ in
            request.path == "/api/memory/status" ? json(#"{"indexed": true, "passages": 200, "job": \#(running)}"#) : json(running)
        }
        let store = IndexStore(api: API(pauses: []) { try await transport.send($0, to: home, token: nil, language: "en") }, pause: .milliseconds(5))
        await store.load()
        try await until { store.job?.progress == 0.25 }
        #expect(store.isBuilding)
        transport.become { request, _, _ in
            request.path == "/api/memory/status" ? json(#"{"indexed": true, "passages": 200, "vectors_ready": 200}"#)
                : json(#"{"id": "9a", "status": "error", "error": "no model"}"#)
        }
        try await until { !store.isBuilding && store.status.value?.hasAllMeaning == true }
        #expect(store.trouble == "no model")
    }
}
