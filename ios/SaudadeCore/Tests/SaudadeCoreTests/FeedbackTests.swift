import Foundation
import Testing
@testable import SaudadeCore

@Suite("Comments and how often it was right", .timeLimit(.minutes(1)))
@MainActor struct FeedbackTests {
    private let examples = Examples(folder: Files.contract).api

    @Test func aCommentSaysWhereItIsFrom() async throws {
        let sent = Sent()
        let api = API(pauses: []) { request in
            await sent.add(try JSONDecoder().decode([String: JSONValue].self, from: request.body ?? Data()))
            return json(#"{"ok": true, "id": 1}"#)
        }
        var comment = NewComment(screen: .person, person: PersonLink(uid: "p1", name: "Ana"))
        #expect(!comment.isReady)
        comment.text = "  The job is old. \n"
        comment.kind = .wrong
        try await api.write(comment)
        comment.isAboutPerson = false
        comment.screen = nil
        try await api.write(comment)
        let same: [String: JSONValue] = ["kind": .text("dado errado"), "text": .text("The job is old.")]
        #expect(await sent.bodies == [same.merging(["screen": .text("person"), "uid": .text("p1")]) { $1 }, same.merging(["screen": .null, "uid": .null]) { $1 }])
    }

    /// The computer refuses a longer one, and a family emoji is many characters there.
    @Test func tooLongIsSaidBefore() {
        var comment = NewComment()
        comment.text = String(repeating: "a", count: NewComment.longest)
        #expect(comment.isReady)
        comment.text += "b"
        #expect(comment.isTooLong && !comment.isReady)
        comment.text = String(repeating: "👨‍👩‍👧‍👦", count: 600)
        #expect(comment.isTooLong)
    }

    @Test func anErasedCommentComesBackAsItWas() async throws {
        let sent = Sent()
        let erased = #"{"id": 7, "ts": 5, "screen": null, "uid": null, "kind": "ideia", "text": "x", "status": "visto"}"#
        let store = CommentsStore(api: API(pauses: []) { request in
            if let body = request.body { await sent.add(try JSONDecoder().decode([String: JSONValue].self, from: body)) }
            return json(request.method == .get ? #"{"items": [\#(erased)]}"# : #"{"ok": true, "removed": \#(erased)}"#)
        })
        await store.load()
        let comment = try #require(store.page.value?.items.first)
        try await store.putBack(try await store.erase(comment))
        try await store.settle(comment, true)
        let whole = try JSONDecoder().decode([String: JSONValue].self, from: Data(erased.utf8))
        #expect(await sent.bodies == [["delete": .bool(true)], whole, ["status": .text("resolvido")]])
    }

    @Test func theShareOfRightAnswers() async throws {
        let quality = try read(Quality.self, #"{"items": {"fact": {"ok": 3, "errado": 1}, "topic": {"ok": 0, "errado": 0}}, "decisions": {"merges_confirmed": 2}}"#)
        #expect(quality.marks.facts.share == 0.75 && quality.marks.topics.share == nil && quality.marks.stories.total == 0 && quality.marks.total == 4)
        #expect(quality.decisions.same == 2 && quality.decisions.rolesChanged == 0)
        #expect(try await examples.quality().marks.total > 0)
    }

    @Test func theExamplesHaveComments() async throws {
        let items = try await examples.comments().items
        #expect(items.count == 3 && items.filter(\.isSettled).count == 1 && items.contains { $0.uid != nil })
        #expect(items.allSatisfy { SaudadeCore.Comment.Kind(rawValue: $0.kindCode) != nil && $0.screen.flatMap(SaudadeCore.Comment.Screen.init) != nil })
    }
}
