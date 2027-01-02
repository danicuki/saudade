import Foundation
import Testing
@testable import SaudadeCore

@Suite("Preferences", .timeLimit(.minutes(1)))
@MainActor struct PreferencesTests {
    private let examples = Examples(folder: Files.contract).api

    @Test func theExamplesHaveEveryKind() async throws {
        let store = PreferencesStore(api: examples)
        await store.load()
        let page = try #require(store.page.value)
        #expect(Set(page.settings.map(\.kind)) == [.text, .list, .bool, .int, .choice, .multi, .order])
        #expect(page.settings.allSatisfy { setting in !setting.label.isEmpty && !setting.help.isEmpty && page.groups.contains { $0.key == setting.group } })
        #expect(page.settings.filter { $0.kind == .int }.allSatisfy { $0.low != nil && $0.high != nil && $0.value != .null })
        #expect(page.settings.filter { [.choice, .multi, .order].contains($0.kind) }.allSatisfy { !$0.choices.isEmpty })
        let region = try #require(page.setting("default_region"))
        #expect(region.isChanged && region.needs != nil && page.settings.contains { $0.goesOnline && !$0.isOn })
        let channels = try #require(page.setting("campaign_channels"))
        #expect(channels.names(channels.value).contains("WhatsApp") && channels.names(.list([.text("fax")])) == ["fax"])
        #expect(store.own.value?.addresses(.mine).isEmpty == false && !store.ownNeedsApply)
    }

    @Test func theSearchLooksInTheWordsOfEachPreference() async throws {
        let page = try await examples.preferences()
        #expect(page.found("", onlyChanged: false).map(\.group.key) == page.groups.map(\.key))
        #expect(page.found("WHATSAPP", onlyChanged: false).flatMap(\.settings).contains { $0.key == "whatsapp_my_names" })
        #expect(page.found("no such words", onlyChanged: false).isEmpty)
        let changed = page.found("", onlyChanged: true)
        #expect(!changed.isEmpty && changed.flatMap(\.settings).allSatisfy(\.isChanged))
        #expect(page.changed(in: changed[0].group) == changed[0].settings.count)
    }

    /// A computer with two switches, the second of which it refuses to change.
    private actor Computer {
        var on = false
        var sent: [JSONValue] = []
        func answer(_ request: Request) throws -> Response {
            let body = try request.body.map { try JSONDecoder().decode([String: JSONValue].self, from: $0) } ?? [:]
            switch (request.method, request.path) {
            case (.post, "/api/preferences"):
                guard case .object(let values)? = body["values"] else { throw Failure.unreadable }
                sent.append(.object(values))
                if values["b"] != nil { throw Failure.refused(text: "not this one", code: "") }
                on = values["a"] == .bool(true)
                return json(page(#", "apply_steps": [{"step": "circulos", "label": "Circles"}]"#))
            case (.post, "/api/preferences/apply"):
                sent.append(.object(body))
                return json(#"{"job": "j1"}"#)
            case (_, "/api/jobs/j1"): return json(#"{"id": "j1", "status": "done", "done": 1}"#)
            case (_, "/api/preferences/me"): return json(#"{"addresses": []}"#)
            default: return json(page(""))
            }
        }
        private func page(_ more: String) -> String {
            #"{"groups": [], "settings": [{"key": "a", "kind": "bool", "value": \#(on), "default": false}, {"key": "b", "kind": "bool", "value": false, "default": false}]\#(more)}"#
        }
    }

    @Test func aSwitchIsSavedAndOneThatIsRefusedGoesBack() async throws {
        let computer = Computer()
        let store = PreferencesStore(api: API(pauses: []) { try await computer.answer($0) }, pause: .milliseconds(5))
        await store.load()
        store[isOn: "a"] = true
        store[isOn: "a"] = false
        store[isOn: "a"] = true
        store[isOn: "b"] = true
        #expect(store[isOn: "a"] && store[isOn: "b"], "the screen follows the finger")
        await store.settled()
        #expect(store[isOn: "a"] && !store[isOn: "b"] && store.trouble == .refused(text: "not this one", code: ""))
        #expect(await computer.sent == [.object(["a": .bool(true)]), .object(["b": .bool(true)])])
        #expect(store.page.value?.setting("a")?.isChanged == true)
        // What follows is asked for once, and is gone when it was done.
        try await store.save("a", .bool(false))
        #expect(store.steps.map(\.key) == ["circulos"])
        try await store.apply()
        while store.work.isRunning { try await Task.sleep(for: .milliseconds(5)) }
        #expect(store.steps.isEmpty)
        #expect(await computer.sent.last == .object(["steps": .list([.text("circulos")])]))
    }

    @Test func theOwnersAddressesAreSavedOneByOne() async throws {
        let store = PreferencesStore(api: API(pauses: []) { request in
            guard request.path == "/api/preferences/me" else { return json("{}") }
            return json(request.method == .get ? #"{"addresses": [{"email": "one@home.example", "state": "mine"}, {"email": "two@home.example", "state": "review"}]}"#
                : #"{"addresses": [{"email": "one@home.example", "state": "mine"}, {"email": "two@home.example", "state": "mine"}]}"#)
        })
        await store.load()
        #expect(store.own.value?.addresses(.review).map(\.email) == ["two@home.example"] && !store.ownNeedsApply)
        #expect(try await store.addOwn("two@home.example") == 1)
        #expect(store.ownNeedsApply && store.own.value?.addresses(.review).isEmpty == true)
        #expect(try await store.addOwn("two@home.example") == 0)
    }
}
