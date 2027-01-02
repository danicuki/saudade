import Foundation
import Testing
@testable import SaudadeCore

@Suite("Sources and updates", .timeLimit(.minutes(1)))
@MainActor struct SourcesTests {
    @Test func theExamplesHaveEachKindOfArchive() async throws {
        let store = SourcesStore(api: Examples(folder: Files.contract).api)
        await store.load()
        let page = try #require(store.page.value)
        let mail = try #require(page.sources.first { $0.key == "gmail" }), chat = try #require(page.sources.first { $0.key == "whatsapp" })
        #expect(mail.channel == "email" && chat.channel == "whatsapp" && chat.groups > 0 && chat.voice?.withSound == 3)
        #expect(page.sources.contains { $0.channel == nil && $0.signals > 0 } && page.sources.contains { $0.channel == nil && $0.cards > 0 })
        #expect(!page.quick.isEmpty && page.heavy.contains { !$0.isReady && $0.time != nil && $0.model != nil } && page.chain.count > 3 && page.late > 0)
        #expect(!page.identities.isEmpty && !store.work.isRunning)
        let voice = try #require(store.voice)
        #expect(voice.messages == 3 && !voice.engine.isReady && voice.job == nil)
    }

    private func page(running id: String?) -> Response {
        json(#"{"sources": [], "identities": [], "steps": [], "fast_chain": [], "running_job": \#(id.map { #"{"id": "\#($0)", "status": "running", "done": 0}"# } ?? "null")}"#)
    }

    private func voice(_ job: String?, written: Int) -> Response {
        json(#"{"messages": 9, "transcribed": \#(written), "engine": {"ok": true}, "job": \#(job.map { #"{"status": "\#($0)", "kind": "voice_transcribe", "done": 1, "total": 4}"# } ?? "null")}"#)
    }

    /// The work the page names is followed to its end, and then the page is asked for again, once.
    @Test func aWorkThatRunsAlreadyIsFollowed() async throws {
        let asked = Count()
        let (running, over, silent) = (page(running: "j1"), page(running: nil), voice(nil, written: 2))
        let store = SourcesStore(api: API(pauses: []) { request in
            let times = await asked.one(request.path)
            return switch request.path {
            case "/api/sources": times == 1 ? running : over
            case "/api/jobs/j1": json(#"{"id": "j1", "status": "\#(times < 3 ? "running" : "done")", "done": 1, "total": 2, "result": {"message": "Ready: Ties."}}"#)
            default: silent
            }
        }, pause: .milliseconds(5))
        await store.load()
        #expect(store.work.isRunning)
        while store.work.isRunning { try await Task.sleep(for: .milliseconds(5)) }
        #expect(store.work.outcome == .done(.ready("Ready: Ties.")))
        while await asked.of("/api/sources") < 2 { try await Task.sleep(for: .milliseconds(5)) }
    }

    @Test func aStepIsAskedForWithItsYes() async throws {
        let sent = Sent()
        let over = page(running: nil)
        let store = SourcesStore(api: API(pauses: []) { request in
            switch request.path {
            case "/api/sources/run", "/api/jobs/stop":
                await sent.add(try JSONDecoder().decode([String: JSONValue].self, from: request.body ?? Data()))
                return json(#"{"job": "j2"}"#)
            case "/api/jobs/j2": return json(#"{"id": "j2", "status": "\#(await sent.bodies.count < 2 ? "running" : "done")", "done": 0}"#)
            default: return over
            }
        }, pause: .milliseconds(5))
        try await store.runAll()
        while store.work.job == nil { try await Task.sleep(for: .milliseconds(5)) }
        try await store.stop()
        while store.work.isRunning { try await Task.sleep(for: .milliseconds(5)) }
        #expect(await sent.bodies == [["step": .text("tudo_rapido"), "confirm": .bool(true)], ["job": .text("j2")]])
    }

    /// While the computer listens the numbers move by themselves, until it ends or the screen goes away.
    @Test func theVoicesAreCountedWhileTheyAreWritten() async throws {
        let asked = Count()
        let (over, begins, goes, ends) = (page(running: nil), voice("running", written: 2), voice("running", written: 3), voice("done", written: 6))
        let store = SourcesStore(api: API(pauses: []) { request in
            guard request.path == "/api/voice/status" else { return over }
            return switch await asked.one(request.path) {
            case 1: begins
            case 2...4: goes
            default: ends
            }
        }, pause: .milliseconds(5))
        await store.load()
        #expect(store.voice?.written == 2 && store.voice?.job?.progress == 0.25)
        while store.voice?.written != 6 { try await Task.sleep(for: .milliseconds(5)) }
        #expect(store.voice?.job?.isRunning == false)
        let times = await asked.of("/api/voice/status")
        try await Task.sleep(for: .milliseconds(30))
        #expect(await asked.of("/api/voice/status") == times, "it stops asking")
    }
}
