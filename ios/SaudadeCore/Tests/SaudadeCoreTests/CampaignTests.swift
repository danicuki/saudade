import Foundation
import Testing
@testable import SaudadeCore

@Suite("Campaigns", .timeLimit(.minutes(1)))
@MainActor struct CampaignTests {
    private let examples = Examples(folder: Files.contract).api

    @Test func theExamplesHaveCampaignsWithPeopleAndGroups() async throws {
        let page = try await examples.campaigns()
        #expect(page.items.count >= 2 && page.pace != nil)
        let article = try #require(page.items.first { $0.kind == "artigo" })
        let store = CampaignStore(api: examples, id: article.id)
        await store.load()
        let campaign = try #require(store.page.value)
        #expect(campaign.campaign.title == article.title && campaign.people.count == article.count)
        #expect(campaign.tiers.allSatisfy { campaign.tierNames[$0]?.isEmpty == false })
        #expect(store.count(.waiting) + store.count(.sent) + store.count(.skipped) == store.count(.all))
        #expect(store.count(.sent) == article.count(where: \.isDone))
        #expect(campaign.people.allSatisfy { !$0.reasons.isEmpty && $0.channel != nil })
        #expect(campaign.groups.contains { !$0.app.isEmpty && $0.members >= $0.relevant })
        #expect(try await examples.home().campaigns == page.items)
        #expect(try await examples.meta().isShow, "nothing may be sent to invented people")
    }

    private func page(_ people: String) -> String {
        #"{"campaign": {"id": 4, "title": "A pier"}, "tiers": ["proximos", "relevantes"], "tier_labels": {"proximos": "close"}, "job": null, "groups": [{"key": "g1", "status": "sugerido", "draft": "Hi all"}], "people": [\#(people)]}"#
    }

    @Test func theNextOneWaitsAndMayBeWrittenTo() async throws {
        let people = #"{"uid": "r1", "tier": "relevantes", "status": "sugerido"}, {"uid": "c1", "tier": "proximos", "status": "aprovado"}, {"uid": "c2", "tier": "proximos", "status": "enviado"}, {"uid": "c3", "tier": "proximos", "status": "sugerido", "excluded": "blocked"}, {"uid": "c4", "tier": "proximos", "status": "sugerido"}"#
        let answer = page(people)
        let store = CampaignStore(api: API(pauses: []) { _ in json(answer) }, id: 4)
        #expect(store.next(after: "c1") == nil)
        await store.load()
        #expect(store.next(after: "c1")?.uid == "c4")       // not the one who was sent, nor the one shut
        #expect(store.next(after: "c4")?.uid == "r1")       // the other tier
        #expect(store.next(after: "r1")?.uid == "c1")       // and around
        #expect(store.people("proximos").map(\.uid) == ["c1", "c3", "c4"])
        store.part = .sent
        #expect(store.people("proximos").map(\.uid) == ["c2"] && store.people("relevantes").isEmpty)
    }

    @Test func aChangeShowsWithoutAskingForEverybodyAgain() async throws {
        let first = page(#"{"uid": "c1", "tier": "proximos", "status": "sugerido", "draft": "Hi", "edited": 0}, {"uid": "c2", "tier": "proximos", "status": "sugerido"}"#)
        let transport = FakeTransport { request, _, _ in
            guard request.method == .post else { return json(first) }
            let sent = try JSONDecoder().decode([String: JSONValue].self, from: request.body ?? Data())
            if request.path.hasSuffix("/groups") {
                #expect(sent == ["key": .text("g1"), "status": .text("pulado"), "note": .text("too many")])
                return json(#"{"key": "g1", "status": "pulado", "note": "too many"}"#)
            }
            #expect(request.path == "/api/campaigns/4/people/c1" && sent == ["draft": .text("Hello"), "subject": .null])
            return json(#"{"uid": "c1", "tier": "proximos", "status": "sugerido", "draft": "Hello", "edited": 1}"#)
        }
        let store = CampaignStore(api: API(pauses: []) { try await transport.send($0, to: home, token: nil, language: "en") }, id: 4)
        await store.load()
        #expect(store.draftsAtRisk == 1)
        try await store.change("c1", .draft("Hello", subject: nil))
        #expect(store.person("c1")?.draft == "Hello" && store.person("c1")?.isEdited == true && store.draftsAtRisk == 0)
        let change = try await store.changeGroup("g1", .status(.skipped, note: " too many "))
        #expect(change.group.status == .skipped && change.covered == 0)
        #expect(store.group("g1")?.status == .suggested, "the page came again after the group: its members changed too")
    }

    @Test func whoSaidYesKeepsTheirAddress() {
        #expect(RecipientChange.accepted(email: "zoe@mail.example").body == ["status": .text("aceitou"), "subscribe_email": .text("zoe@mail.example")])
        #expect(RecipientChange.noConsent.body == ["consent": .bool(false)])
        #expect(RecipientChange.status(.skipped, note: "  ").body == ["status": .text("pulado")])
        #expect(RecipientChange.status(.skipped, note: String(repeating: "a", count: 400)).body["note"] == .text(String(repeating: "a", count: 300)))
    }

    @Test func theFormIsCheckedBeforeItIsSent() {
        var form = NewCampaign()
        #expect(form.problem == .noTitle)
        form.title = "  A pier  "
        #expect(form.problem == nil)
        for (link, good) in [("ftp://pier.example", false), ("https://", false), ("pier.example", false), (" HTTPS://pier.example/a ", true)] {
            form.url = link
            #expect((form.problem == nil) == good, "\(link)")
        }
        form.otherTitle = "Um cais"
        #expect(form.problem == .noOtherLanguage)
        (form.language, form.otherLanguage) = ("pt", "pt")
        #expect(form.problem == .sameLanguage)
        form.otherLanguage = "en"
        #expect(form.problem == nil)
        guard case .object(let body) = form.body else { return #expect(Bool(false)) }
        #expect(body["title"] == .text("A pier") && body["kind"] == .text("artigo") && body["other_language"] == .text("en"))
    }

    @Test func aLinkFillsOnlyWhatIsEmpty() throws {
        let read = try JSONDecoder().decode(LinkContent.self, from: Data(#"{"title": "A pier", "text": "Wood and salt.", "language": "en", "site": "pier.example"}"#.utf8))
        var form = NewCampaign()
        form.title = "Mine"
        form.fill(read)
        #expect(form.title == "Mine" && form.text == "Wood and salt." && form.language == "en")
        form.fillOther(read)
        #expect(form.otherTitle == "A pier" && form.otherLanguage == "en")
    }

    @Test func aWorkSaysWhatItDid() throws {
        func kind(_ text: String) throws -> CampaignOutcome.Kind? {
            try JSONDecoder().decode(CampaignJob.self, from: Data(#"{"result": \#(text)}"#.utf8)).result?.kind
        }
        #expect(try kind(#"{"tiers": {"proximos": 3, "relevantes": 2}, "method_code": "vectors", "groups": {"picked": 1}, "coverage": 1}"#)
            == .chosen(people: 5, groups: 1, hasTopics: true, isPartial: false))
        #expect(try kind(#"{"tiers": {"proximos": 3}, "method_code": "none", "coverage": 0.4}"#) == .chosen(people: 3, groups: 0, hasTopics: false, isPartial: true))
        #expect(try kind(#"{"done": 7, "failed": 2, "skipped": 1}"#) == .written(7, failed: 2))
        #expect(try kind(#"{"uid": "c1", "draft": "Hi"}"#) == .one)
    }

    @Test func whatIsTypedIsSavedInItsOrder() async throws {
        var sent: [String] = []
        let (gate, open) = AsyncStream<Void>.makeStream()
        let message = MessageText(text: "Hi", subject: nil) { words in
            if sent.isEmpty { for await _ in gate { break } }
            sent.append(words.text)
        }
        try await message.save()
        #expect(sent.isEmpty && !message.isChanged, "nothing was typed")
        message.text = "Hi Zoe"
        let first = Task { try await message.save() }
        while !message.isSaving { await Task.yield() }
        message.text = "Hi Zoe, a pier"
        message.take(text: "From the model", subject: nil)
        #expect(message.text == "Hi Zoe, a pier", "the owner is writing")
        let second = Task { try await message.save() }
        open.yield()
        try await first.value
        try await second.value
        #expect(sent == ["Hi Zoe", "Hi Zoe, a pier"] && !message.isChanged)
        message.take(text: "From the model", subject: "A pier")
        #expect(message.text == "From the model" && message.subject == "A pier" && !message.isChanged)
    }

    @Test func aMessageNotSavedStaysChanged() async {
        let message = MessageText(text: nil) { _ in throw Failure.unreachable }
        message.text = "Hello"
        await #expect(throws: Failure.unreachable) { try await message.save() }
        #expect(message.isChanged && !message.isSaving)
    }

    @Test func onlyKnownKindsOfAddressOpen() throws {
        func person(_ link: String) throws -> Recipient {
            try JSONDecoder().decode(Recipient.self, from: Data(#"{"uid": "a", "channel": "signal", "link": "\#(link)"}"#.utf8))
        }
        for link in ["mailto:zoe@mail.example?subject=A%20pier", "sms:+15550100", "https://signal.me/#p/+15550100", "tg://user?id=5"] {
            #expect(try person(link).way?.absoluteString == link)
        }
        #expect(try person("saudade-other://open").way == nil)
        #expect(try person("").way == nil)
        #expect(try !person("sms:+15550100").takesWords)
    }

    @Test func nobodyInventedIsWrittenTo() async throws {
        #expect(try await !CampaignStore(api: examples, id: 1).isReal())
        #expect(try await CampaignStore(api: API(pauses: []) { _ in json(#"{"demo": false}"#) }, id: 1).isReal())
        await #expect(throws: Failure.unreachable) { try await CampaignStore(api: API(pauses: []) { _ in throw Failure.unreachable }, id: 1).isReal() }
    }

    /// The page is asked for again when the work ends, and says what came of it.
    @Test func aWorkOfTheCampaignIsFollowed() async throws {
        let answer = #"{"campaign": {"id": 4}, "job": "j1", "tiers": [], "people": []}"#
        let store = CampaignStore(api: API(pauses: []) { request in
            request.path == "/api/jobs/j1" ? json(#"{"id": "j1", "status": "done", "result": {"done": 2, "failed": 0}}"#) : json(answer)
        }, id: 4, pause: .milliseconds(5))
        await store.load()
        #expect(store.work.isRunning)
        while store.outcome == nil { try await Task.sleep(for: .milliseconds(5)) }
        #expect(store.work.ended == "j1" && !store.work.isRunning)
        #expect(store.outcome?.kind == .written(2, failed: 0))
        store.putAway()
        #expect(store.outcome == nil)
    }
}
