import Foundation
import Testing
@testable import SaudadeCore

@Suite("Review", .timeLimit(.minutes(1)))
@MainActor struct ReviewTests {
    private struct Card: Identifiable, Sendable, Equatable { let id: Int }
    private let examples = Examples(folder: Files.contract).api

    /// What was taken back, in order.
    private actor Log {
        private(set) var undone: [Int] = []
        func add(_ id: Int) { undone.append(id) }
    }

    private func queue(_ count: Int, total: Int? = nil) -> Queue<Card> {
        Queue { ((1...count).map(Card.init), total ?? count) }
    }

    @Test func oneQuestionAtATimeAndBack() async throws {
        let (queue, log) = (queue(3), Log())
        await queue.load()
        #expect(queue.current?.id == 1 && queue.total == 3 && !queue.canUndo)
        for id in 1...2 { try await queue.answer { { await log.add(id) } } }
        #expect(queue.current?.id == 3 && queue.total == 1)
        try await queue.undo()
        try await queue.undo()
        #expect(queue.waiting.map(\.id) == [1, 2, 3] && queue.total == 3 && !queue.canUndo)
        #expect(await log.undone == [2, 1])
    }

    @Test func anAnswerThatFailsKeepsTheQuestion() async {
        let queue = queue(2)
        await queue.load()
        await #expect(throws: Failure.unreachable) { try await queue.answer { throw Failure.unreachable } }
        #expect(queue.current?.id == 1 && !queue.isSaving && !queue.canUndo)
    }

    @Test func skippedQuestionsWait() async throws {
        let queue = queue(3)
        await queue.load()
        queue.skip()
        #expect(queue.current?.id == 2)
        await queue.load()
        #expect(queue.waiting.map(\.id) == [2, 3] && queue.skipped.map(\.id) == [1])
        for _ in 1...2 { try await queue.answer { nil } }
        #expect(queue.current == nil && queue.total == 1)
        queue.lookAgain()
        #expect(queue.current?.id == 1)
    }

    @Test func anAnswerCanSettleOthers() async throws {
        let queue = queue(4)
        await queue.load()
        try await queue.answer(also: { $0.id == 3 }) { {} }
        #expect(queue.waiting.map(\.id) == [2, 4] && queue.total == 2)
        try await queue.undo()
        #expect(queue.waiting.map(\.id) == [1, 3, 2, 4] && queue.total == 4)
    }

    @Test func pilesKeepTheirNumbersInOrder() {
        var piles = Piles([10, 20, 30])
        #expect(piles.people == 3 && piles.lists == [[10], [20], [30]])
        piles.put(30, in: 1)
        #expect(piles.lists == [[10, 30], [20]] && piles.number[20] == 2)
        piles.put(10, in: 3)
        #expect(piles.lists == [[10], [20], [30]])
        piles.join()
        #expect(piles.people == 1 && piles.lists == [[10, 20, 30]])
        piles.separate()
        #expect(piles == Piles([10, 20, 30]))
    }

    @Test func likelyPairsStartWithTheComputersAnswer() async throws {
        let pairs = #"{"items": [{"id": 1, "p": 0.97, "start": "same"}, {"id": 2, "p": 0.02, "start": "diff"}, {"id": 3, "p": 0.95, "start": "same"}], "total": 3}"#
        let transport = FakeTransport { request, _, _ in
            guard request.method == .post else { return json(pairs) }
            if request.path.hasSuffix("batch") {
                let sent = try JSONDecoder().decode([String: [[String: JSONValue]]].self, from: request.body ?? Data())
                #expect(sent["decisions"]?.map { $0["id"] } == [.whole(1), .whole(2)])
                #expect(sent["decisions"]?.map { $0["same"] } == [.bool(true), .bool(false)])
            }
            return json(#"{"undo": [[1, 2, null, "pending"]], "waiting": 2}"#)
        }
        let store = LikelyStore(api: API(pauses: []) { try await transport.send($0, to: home, token: nil, language: "en") })
        await store.load()
        #expect(store.choices == [1: .same, 2: .different, 3: .same])
        store.choices[3] = .skip
        #expect(try await store.save() == 2)
        #expect(store.canUndo && store.choices[3] == .skip)
        try await store.undo()
        #expect(!store.canUndo)
    }

    @Test func theWorkOnTheMapIsFollowedToItsEnd() async throws {
        let transport = FakeTransport { request, _, _ in
            request.method == .post ? json(#"{"job": "5a"}"#) : json(#"{"id": "5a", "status": "running", "done": 1, "total": 4}"#)
        }
        let work = MapWork(api: API(pauses: []) { try await transport.send($0, to: home, token: nil, language: "en") }, pause: .milliseconds(5))
        try await work.start { try await $0.applyDecisions() }
        while work.job?.progress != 0.25 { try await Task.sleep(for: .milliseconds(5)) }
        #expect(work.isRunning)
        transport.become { _, _, _ in json(#"{"id": "5a", "status": "done", "result": {"message": "Ready."}}"#) }
        while work.isRunning { try await Task.sleep(for: .milliseconds(5)) }
        #expect(work.outcome == .done(.ready("Ready.")))
    }

    @Test func theExamplesHaveEveryKindOfQuestion() async throws {
        let pairs = try await examples.pairs()
        #expect(pairs.pending > 0 && pairs.items.count == pairs.pending && pairs.items[0].facts?.isEmpty == false)
        #expect(try await examples.likelyPairs().items.isEmpty == false)
        let who = try #require(try await examples.whoIs().items.first)
        #expect(who.person.name.split(separator: " ").count == 1 && who.candidates.count > 1 && who.candidates[0].against == who.person.identity)
        #expect(try #require(try await examples.sameNames().items.first).entries.count >= 3)
        #expect(try await examples.joined().items.isEmpty == false)
        await #expect(throws: Failure.refused(text: "", code: Examples.readOnly)) { try await examples.decide(pairs.items[0], same: true) }
    }
}
