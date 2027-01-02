import Foundation

/// The questions the app asks, one function each. The routes, their queries and their answers are the
/// ones of the web page (`src/contacts/web/`); the codes sent are its codes.
public struct API: Sendable {
    public typealias Send = @Sendable (Request) async throws -> Response

    private let send: Send
    /// Called when the computer says this phone was removed.
    private let removed: @Sendable () async -> Void
    /// Waits before asking a busy computer again.
    private let pauses: [Duration]

    public init(pauses: [Duration] = [.seconds(1), .seconds(2)], removed: @escaping @Sendable () async -> Void = {},
                send: @escaping Send) {
        self.pauses = pauses
        self.removed = removed
        self.send = send
    }

    // MARK: Home

    public func home() async throws -> Home { try await ask(Request(get: "/api/home")) }
    public func reconnections() async throws -> Reconnections { try await ask(Request(get: "/api/home/reconnect")) }
    public func uncertainRoles() async throws -> UncertainRoles { try await ask(Request(get: "/api/review/roles")) }

    /// `day` is the phone's own day ("2026-03-09") and `minutes` its distance from UTC.
    public func thisDay(_ day: String, minutesFromUTC minutes: Int) async throws -> ThisDay {
        try await ask(Request(get: "/api/rewind/today", [("day", day), ("tz", String(minutes))]))
    }

    // MARK: People

    public static let pageSize = 50

    public func people(_ query: PeopleQuery, page: Int = 1) async throws -> PeoplePage {
        try await ask(Request(get: "/api/people", query.items(page: page, size: Self.pageSize)))
    }

    public func meta() async throws -> Meta { try await ask(Request(get: "/api/meta")) }
    public func places() async throws -> PlaceFilters { try await ask(Request(get: "/api/places/filters")) }
    public enum Action: Sendable, Equatable {
        /// Adds this role (now) to what the owner said.
        case role(RoleCode)
        case noRole
        /// Back to what the computer guesses.
        case forgetRoles
        case keepOut(Bool)
        case company
        case notPerson
        case person
        case list(Int)

        var body: [String: JSONValue] {
            switch self {
            case .role(let role): ["action": .text("role"), "value": .text(role.rawValue)]
            case .noRole: ["action": .text("role"), "value": .text("")]
            case .forgetRoles: ["action": .text("role"), "value": .text("__reset__")]
            case .keepOut(let on): ["action": .text("dnc"), "value": .bool(on)]
            case .company: ["action": .text("kind"), "value": .text("organizacao")]
            case .notPerson: ["action": .text("kind"), "value": .text("outro")]
            case .person: ["action": .text("kind"), "value": .text("pessoa")]
            case .list(let id): ["action": .text("list"), "value": .whole(id)]
            }
        }
    }

    public func act(_ action: Action, on uids: [String]) async throws -> ActionResult {
        try await ask(Request(post: "/api/people/batch", .object(action.body.merging(["uids": .list(uids.map(JSONValue.text))]) { $1 })))
    }

    public func undo(_ items: [JSONValue]) async throws {
        try await tell(Request(post: "/api/people/batch-undo", .object(["undo": .list(items)])))
    }

    // MARK: One person

    public func person(_ uid: String) async throws -> Person { try await ask(Request(get: "/api/person/\(uid)")) }
    public func preview(_ uid: String, count: Int = 20) async throws -> Recent {
        try await ask(Request(get: "/api/person/\(uid)/preview", [("n", String(count))]))
    }

    /// The person's photo, as the computer keeps it.
    public func photo(_ uid: String) async throws -> Data {
        try await answer(Request(get: "/api/people/\(uid)/photo")).data
    }

    /// An empty name gives back the one of the sources.
    public func rename(_ uid: String, to name: String) async throws {
        try await tell(Request(post: "/api/person/\(uid)/name", .object(["name": name.isEmpty ? .null : .text(name)])))
    }

    /// Exactly these roles: code -> true now, false before. Empty: none of them.
    public func setRoles(_ uid: String, _ roles: [RoleCode: Bool]) async throws {
        let said = Dictionary(uniqueKeysWithValues: roles.map { ($0.key.rawValue, JSONValue.text($0.value ? "atual" : "passado")) })
        try await tell(Request(post: "/api/person/\(uid)/roles", .object(["roles": .object(said)])))
    }

    public func forgetRoles(_ uid: String) async throws {
        try await tell(Request(post: "/api/person/\(uid)/roles", .object(["reset": .bool(true)])))
    }

    public func setNote(_ uid: String, _ note: String) async throws {
        try await tell(Request(post: "/api/person/\(uid)/note", .object(["note": .text(note)])))
    }

    public enum PlaceWord: Sendable, Equatable { case lives(String), unknown, guess }

    public func setPlace(_ uid: String, _ place: PlaceWord) async throws {
        let body: JSONValue = switch place {
        case .lives(let text): .object(["place": .text(text)])
        case .unknown: .object(["clear": .bool(true)])
        case .guess: .object(["place": .null])
        }
        try await tell(Request(post: "/api/person/\(uid)/place", body))
    }

    /// "f", "m", "none" (not said), or nil: back to the guess.
    public func setGender(_ uid: String, _ gender: String?) async throws {
        try await tell(Request(post: "/api/person/\(uid)/gender", .object(["gender": gender.map(JSONValue.text) ?? .null])))
    }

    public enum Area: String, Sendable { case fact, topic, story }

    /// Right, wrong, or nil to take the answer back.
    public func judge(_ uid: String, _ area: Area, ref: String, right: Bool?) async throws {
        try await tell(Request(post: "/api/person/\(uid)/feedback", .object([
            "area": .text(area.rawValue), "ref": .text(ref),
            "verdict": right.map { .text($0 ? "ok" : "errado") } ?? .null,
        ])))
    }

    public func judgeLife(_ uid: String, key: String, right: Bool?) async throws -> [LifeFact] {
        let answer: LifeAnswer = try await ask(Request(post: "/api/person/\(uid)/life-fact", .object([
            "key": .text(key), "verdict": right.map { .text($0 ? "right" : "wrong") } ?? .null,
        ])))
        return answer.life
    }

    public func proof(_ uid: String, key: String) async throws -> Proof {
        try await ask(Request(get: "/api/person/\(uid)/life-fact", [("key", key)]))
    }

    /// The owner says the weak joins of this person are right.
    public func confirmJoins(_ uid: String) async throws {
        try await tell(Request(post: "/api/person/\(uid)/confirm-joins"))
    }

    // MARK: The owner's lists

    public func lists() async throws -> [OwnerList] {
        let answer: OwnerLists = try await ask(Request(get: "/api/lists"))
        return answer.lists
    }

    /// `words`: what helps to find who belongs, with commas between them.
    public func createList(_ name: String, words: String = "") async throws -> OwnerList {
        try await ask(Request(post: "/api/lists", .object(["name": .text(name), "words": .text(words)])))
    }

    public func list(_ id: Int) async throws -> ListPage { try await ask(Request(get: "/api/lists/\(id)")) }

    public func changeList(_ id: Int, name: String, words: String) async throws -> OwnerList {
        try await ask(Request(post: "/api/lists/\(id)", .object(["name": .text(name), "words": .text(words)])))
    }

    public func deleteList(_ id: Int) async throws { try await tell(Request(post: "/api/lists/\(id)/delete")) }

    /// Whether this person is in the list; nil takes the owner's word back.
    @discardableResult
    public func setInList(_ uid: String, list: Int, member: Bool?) async throws -> MemberChange {
        try await ask(Request(post: "/api/lists/\(list)/member", .object(["uid": .text(uid), "member": member.map(JSONValue.bool) ?? .null])))
    }

    public func suggestions(_ list: Int) async throws -> ListSuggestions { try await ask(Request(get: "/api/lists/\(list)/suggestions")) }
    public func evidence(_ list: Int, of uid: String) async throws -> ListEvidence {
        try await ask(Request(get: "/api/lists/\(list)/evidence", [("uid", uid)]))
    }

    public func looseAddresses(_ list: Int, aside: Bool = false) async throws -> LooseAddresses {
        try await ask(Request(get: "/api/lists/\(list)/unmatched", aside ? [("aside", "1"), ("limit", "100")] : [("limit", "40")]))
    }

    /// This address is this person's: it joins them, and so they are in the list.
    public func link(_ address: String, to uid: String, list: Int) async throws -> LinkedAddress {
        try await ask(Request(post: "/api/lists/\(list)/link", .object(["address": .text(address), "uid": .text(uid)])))
    }

    // MARK: Who is who

    public func addEmail(_ email: String, to uid: String) async throws {
        try await tell(Request(post: "/api/person/\(uid)/add-email", .object(["email": .text(email)])))
    }

    /// The address is theirs and works, it does not work any more, or nil to take the word back.
    public func say(email: String, of uid: String, works: Bool?) async throws {
        try await tell(Request(post: "/api/person/\(uid)/email", .object([
            "email": .text(email), "verdict": works.map { .text($0 ? "ok" : "morto") } ?? .null,
        ])))
    }

    /// Two pages are one person. It shows after the people are put together again.
    public func join(_ uid: String, with other: String) async throws -> WayBack {
        try await ask(Request(post: "/api/person/\(uid)/join", .object(["other": .text(other)])))
    }

    /// Some of the addresses are somebody else's. It shows after the people are put together again.
    public func separate(_ identities: [Person.Identity], from uid: String) async throws -> WayBack {
        try await ask(Request(post: "/api/person/\(uid)/split", .object(["identities": .list(identities.map {
            .object(["kind": .text($0.kindCode), "value": .text($0.value)])
        })])))
    }

    public func thisIsMe(_ uid: String) async throws -> BecameMe {
        try await ask(Request(post: "/api/person/\(uid)/this-is-me", .object([:])))
    }

    /// Puts the people together again after the owner's decisions, and then the story and the roles of these.
    public func rebuild(_ uids: [String], readsOwnerAgain: Bool = false) async throws -> Started {
        var body: [String: JSONValue] = ["uids": .list(uids.map(JSONValue.text))]
        if readsOwnerAgain { body["identify"] = .bool(true) }
        return try await ask(Request(post: "/api/people/rebuild", .object(body)))
    }

    public func writeStory(_ uid: String) async throws -> Started { try await ask(Request(post: "/api/person/\(uid)/story", .object([:]))) }

    /// Names all the topics again, in the language of the app.
    public func rewriteTopics() async throws -> Started { try await ask(Request(post: "/api/topics/rewrite", .object([:]))) }

    public func removeEmail(_ email: String, from uid: String) async throws {
        try await tell(Request(post: "/api/person/\(uid)/remove-email", .object(["email": .text(email)])))
    }

    /// An address of nobody in the map, or back to the ones waiting for a person.
    public func setAside(_ address: String, _ aside: Bool, list: Int) async throws {
        try await tell(Request(post: "/api/lists/\(list)/aside", .object(["address": .text(address), "aside": .bool(aside)])))
    }

    /// Reads the email addresses in a text into the list; `replacing` the ones brought before.
    public func importAddresses(_ text: String, into list: Int, replacing: Bool) async throws -> ImportedAddresses {
        try await ask(Request(post: "/api/lists/\(list)/addresses", .object(["text": .text(text), "mode": .text(replacing ? "replace" : "add")]), timeout: 120))
    }

    // MARK: Circles

    /// All of them, with the ones the owner hid.
    public func circles() async throws -> CirclesPage { try await ask(Request(get: "/api/circles", [("hidden", "1")])) }
    public func circle(_ key: String) async throws -> CirclePage { try await ask(Request(get: "/api/circles/\(key)")) }

    /// An empty name gives back the automatic one.
    public func renameCircle(_ key: String, to name: String) async throws {
        try await tell(Request(post: "/api/circles/\(key)", .object(["name": name.isEmpty ? .null : .text(name)])))
    }

    public func hideCircle(_ key: String, _ hidden: Bool) async throws {
        try await tell(Request(post: "/api/circles/\(key)", .object(["hidden": .bool(hidden)])))
    }

    /// Whether this person is of the circle; nil takes the owner's word back.
    public func setInCircle(_ uid: String, circle: String, member: Bool?) async throws {
        try await tell(Request(post: "/api/circles/\(circle)/member", .object(["uid": .text(uid), "member": member.map(JSONValue.bool) ?? .null])))
    }

    /// Names them again in the language of the app, with the model on the computer.
    public func rewriteCircles() async throws -> Started { try await ask(Request(post: "/api/circles/rewrite")) }

    // MARK: Companies

    public func companies(_ query: CompaniesQuery, page: Int) async throws -> CompaniesPage {
        try await ask(Request(get: "/api/companies", [("q", query.words), ("sort", query.sort.rawValue), ("dir", query.sort.direction),
                                                      ("size", "50"), ("page", String(page))]))
    }

    public func company(_ uid: String) async throws -> CompanyPage { try await ask(Request(get: "/api/companies/\(uid)")) }

    // MARK: Ties and relations

    /// The people closest to the owner and the ties between them, or the ones of a circle.
    public func ties(circle: String? = nil) async throws -> TieGraph {
        try await ask(Request(get: "/api/ties", [("n", "100")] + (circle.map { [("circle", $0)] } ?? [])))
    }

    public func ties(of uid: String) async throws -> PersonTies { try await ask(Request(get: "/api/ties/person/\(uid)")) }
    public func tie(_ one: String, _ other: String) async throws -> TiePath {
        try await ask(Request(get: "/api/ties/path", [("a", one), ("b", other)]))
    }

    public func relationQuestions(_ limit: Int = 30) async throws -> RelationQuestions {
        try await ask(Request(get: "/api/review/relations", [("limit", String(limit))]))
    }

    /// What the logic found before and the owner did not confirm yet.
    public func deductions() async throws -> Deductions { try await ask(Request(get: "/api/relations/deductions", [("limit", "40")])) }

    /// Runs the logic of kinship over what the owner said, and gives what it found.
    public func deduceRelations() async throws -> Deductions { try await ask(Request(post: "/api/relations/deduce")) }

    /// The owner's word: `b` is this of `a`; nil takes it back.
    public func setRelation(_ question: RelationQuestion, _ code: String?) async throws {
        let word = code.map(JSONValue.text) ?? .null
        if question.a.isMe == true {
            try await tell(Request(post: "/api/person/\(question.b.uid)/parentesco", .object(["kind": word])))
        } else {
            try await tell(Request(post: "/api/relations", .object(["a": .text(question.a.uid), "b": .text(question.b.uid), "relation": word])))
        }
    }

    // MARK: Maps

    /// Where people live. The codes of closeness and role are the ones of the list of people.
    public func placesPage(circle: String = "", role: String = "") async throws -> PlacesPage {
        try await ask(Request(get: "/api/places", [("circle", circle), ("role", role)].filter { !$0.1.isEmpty }))
    }

    public func world() async throws -> WorldShapes { try await ask(Request(get: "/api/places/world")) }
    public func closenessMap() async throws -> ClosenessMap { try await ask(Request(get: "/api/map")) }

    // MARK: Messages

    public func conversations(_ query: MessagesQuery, page: Int = 1) async throws -> ConversationsPage {
        try await ask(Request(get: "/api/messages/threads", query.items(page: page, size: Self.pageSize)))
    }

    public func conversation(_ id: String, _ part: ConversationPart) async throws -> Conversation {
        var items = [("id", id), ("limit", "60"), ("q", String(part.words.prefix(200))), ("voice", part.voice.rawValue),
                     ("person", part.person ?? ""), ("all", part.everyone ? "1" : "")]
        switch part.place {
        case .latest: break
        case .around(let cursor): items.append(("around", cursor))
        case .month(let month): items.append(("month", month))
        case .before(let cursor): items.append(("before", cursor))
        case .after(let cursor): items.append(("after", cursor))
        }
        return try await ask(Request(get: "/api/messages/thread", items.filter { !$0.1.isEmpty }))
    }

    /// The sound of a voice message, in a form an iPhone plays when there is one.
    public func voice(_ sound: String) async throws -> Data {
        let data = try await answer(Request(get: "/api/voice/\(sound)")).data
        return VoiceFile.caf(fromOgg: data) ?? data
    }

    /// The conversation a passage comes from, as the list shows it.
    public func conversation(of passage: Citation) async throws -> ConversationRow? {
        var query = MessagesQuery(person: passage.isGroup ? nil : passage.people.lazy.compactMap(\.uid).first)
        query.channels = [passage.channel]
        query.groups = passage.isGroup ? .only : .without
        query.month = String(passage.date.prefix(7))
        let title = passage.title ?? ""
        let rows = try await conversations(query).rows
        return rows.first { !title.isEmpty && ($0.title == title || !title.places(of: $0.subject).isEmpty) } ?? (title.isEmpty ? rows.first : nil)
    }

    // MARK: Ask

    public func ask(_ question: Question) async throws -> Started {
        try await ask(Request(post: "/api/memory/ask", .object([
            "question": .text(question.text), "uid": question.person.map { .text($0.uid) } ?? .null,
            "groups": .bool(question.groups), "deep": .bool(question.deep),
        ])))
    }

    public func askJob(_ id: String) async throws -> AskJob { try await ask(Request(get: "/api/jobs/\(id)")) }
    public func stop(job id: String) async throws { try await tell(Request(post: "/api/jobs/stop", .object(["job": .text(id)]))) }

    /// Right, wrong (with what would be right), or nil to take it back.
    public func judgeAnswer(job id: String, right: Bool?, expected: String? = nil) async throws -> Answer.Verdict {
        var body: [String: JSONValue] = ["job": .text(id), "verdict": right.map { .text($0 ? "ok" : "errado") } ?? .null]
        if let expected { body["expected"] = .text(expected) }
        return try await ask(Request(post: "/api/memory/verdict", .object(body)))
    }

    public func markedQuestions() async throws -> MarkedQuestions { try await ask(Request(get: "/api/memory/verdicts")) }
    public func unmark(_ id: String) async throws {
        try await tell(Request(post: "/api/memory/verdict", .object(["id": .text(id), "verdict": .null])))
    }

    public func memoryStatus() async throws -> MemoryStatus { try await ask(Request(get: "/api/memory/status")) }
    /// Builds or refreshes the index of words, and with `meaning` what the search by meaning needs.
    public func buildIndex(meaning: Bool) async throws -> Started {
        try await ask(Request(post: "/api/memory/index", .object(["vectors": .bool(meaning)])))
    }

    // MARK: Review

    public func reviewCounts() async throws -> ReviewCounts { try await ask(Request(get: "/api/review/counts")) }
    public func pairs(_ count: Int = 40) async throws -> PairsPage { try await ask(Request(get: "/api/review/matches", [("limit", "\(count)")])) }
    public func likelyPairs() async throws -> LikelyPage { try await ask(Request(get: "/api/review/likely", [("limit", "30")])) }
    public func whoIs() async throws -> WhoIsPage { try await ask(Request(get: "/api/review/stars", [("limit", "30")])) }
    public func sameNames() async throws -> SameNamePage { try await ask(Request(get: "/api/review/homonyms", [("limit", "30")])) }
    /// `evidence`: one kind only, or "org" for the joins of a person and a company.
    public func joined(evidence: String? = nil) async throws -> JoinedPage {
        try await ask(Request(get: "/api/review/merged", [("limit", "40")] + (evidence.map { [("evidence", $0)] } ?? [])))
    }

    public func decide(_ pair: Pair, same: Bool) async throws -> Decided {
        try await ask(Request(post: "/api/review/matches/\(pair.id)", .object(["same": .bool(same), "idents": pair.identities])))
    }

    public func decide(_ pairs: [(pair: Pair, same: Bool)]) async throws -> Decided {
        try await ask(Request(post: "/api/review/matches/batch", .object(["decisions": .list(pairs.map {
            .object(["id": .whole($0.pair.id), "same": .bool($0.same), "idents": $0.pair.identities])
        })])))
    }

    /// Which of the candidates this person is; none of them when `chosen` is empty.
    public func decide(_ question: WhoIs, chosen: [Int]) async throws -> Decided {
        try await ask(Request(post: "/api/review/stars", .object([
            "pairs": .list(question.candidates.map { .list([.whole($0.against), .whole($0.side.identity)]) }),
            "chosen": chosen.isEmpty ? .null : .list(chosen.map(JSONValue.whole)),
        ])))
    }

    public func decide(_ piles: Piles) async throws -> Decided {
        try await ask(Request(post: "/api/review/homonyms", .object(["piles": .list(piles.lists.map { .list($0.map(JSONValue.whole)) })])))
    }

    public func decide(_ joined: Joined, same: Bool) async throws -> Decided {
        try await ask(Request(post: "/api/review/merged/\(joined.first)-\(joined.second)", .object(["same": .bool(same)])))
    }

    public func undoDecisions(_ pairs: [JSONValue]) async throws {
        try await tell(Request(post: "/api/review/undo", .object(["pairs": .list(pairs)])))
    }

    /// Makes the map follow the decisions. It takes about a minute, on the computer.
    public func applyDecisions() async throws -> Started { try await rebuild([]) }

    // MARK: What the owner thinks of it

    public func quality() async throws -> Quality { try await ask(Request(get: "/api/feedback/stats")) }
    public func comments() async throws -> CommentsPage { try await ask(Request(get: "/api/feedback/comments")) }
    public func write(_ comment: NewComment) async throws { try await tell(Request(post: "/api/feedback/comment", comment.body)) }

    public func settle(_ comment: Comment, _ isSettled: Bool) async throws {
        try await tell(Request(post: "/api/feedback/comment/\(comment.id)", .object(["status": .text(isSettled ? "resolvido" : "novo")])))
    }

    public func erase(_ comment: Comment) async throws -> ErasedComment {
        try await ask(Request(post: "/api/feedback/comment/\(comment.id)", .object(["delete": .bool(true)])))
    }

    public func putBack(_ removed: JSONValue) async throws { try await tell(Request(post: "/api/feedback/comment/restore", removed)) }

    public func currentJob() async throws -> MapJob? {
        let current: CurrentJob = try await ask(Request(get: "/api/jobs/current"))
        return current.job
    }

    // MARK: Preferences

    public func preferences() async throws -> Preferences { try await ask(Request(get: "/api/preferences")) }
    /// Nothing is written when one of them is wrong.
    public func savePreferences(_ values: [String: JSONValue]) async throws -> SavedPreferences {
        try await ask(Request(post: "/api/preferences", .object(["values": .object(values)])))
    }
    public func applyPreferences(_ steps: [String]) async throws -> Started {
        try await ask(Request(post: "/api/preferences/apply", .object(["steps": .list(steps.map(JSONValue.text))])))
    }

    public func ownAddresses() async throws -> OwnAddresses { try await ask(Request(get: "/api/preferences/me")) }
    public func addOwnAddresses(_ emails: String) async throws -> OwnAddresses {
        try await ask(Request(post: "/api/preferences/me", .object(["action": .text("add"), "emails": .text(emails)])))
    }
    public func say(ownAddress email: String, isMine: Bool) async throws -> OwnAddresses {
        try await ask(Request(post: "/api/preferences/me", .object(["action": .text(isMine ? "mine" : "not_mine"), "email": .text(email)])))
    }
    /// Reads the messages again with the owner's addresses as they are now, and the people after them.
    public func applyOwnAddresses() async throws -> Started { try await rebuild([], readsOwnerAgain: true) }

    // MARK: Rewind

    public func life() async throws -> Life { try await ask(Request(get: "/api/rewind/life")) }
    public func lifeYear(_ year: Int) async throws -> LifeYear { try await ask(Request(get: "/api/rewind/year", [("year", String(year))])) }

    // MARK: Sources and updates

    public func sources() async throws -> SourcesPage { try await ask(Request(get: "/api/sources")) }

    /// Works one step out again, or all the quick ones with "tudo_rapido". Who calls has already asked.
    public func update(_ step: String) async throws -> Started {
        try await ask(Request(post: "/api/sources/run", .object(["step": .text(step), "confirm": .bool(true)])))
    }

    public func voiceStatus() async throws -> VoiceStatus { try await ask(Request(get: "/api/voice/status")) }
    public func writeVoices(failedToo: Bool) async throws {
        try await tell(Request(post: "/api/voice/transcribe", .object(["retry_failed": .bool(failedToo)])))
    }
    public func stopVoices() async throws { try await tell(Request(post: "/api/voice/stop", .object([:]))) }

    // MARK: What is new

    /// `part` and `from`: the next ones of one list.
    public func news(_ period: NewsPeriod, _ part: NewsStore.Part? = nil, from: Int = 0) async throws -> News {
        var items = [("period", period.rawValue), ("limit", "50")]
        switch part {
        case .people: items.append(("people_offset", String(from)))
        case .conversations: items.append(("conv_offset", String(from)))
        case .groups: items.append(("groups_offset", String(from)))
        case nil: break
        }
        return try await ask(Request(get: "/api/news", items))
    }

    @discardableResult
    public func markSeen(until now: Int?) async throws -> SeenChange {
        try await ask(Request(post: "/api/news/seen", .object(now.map { ["at": .whole($0)] } ?? [:])))
    }

    public func restoreSeen(_ before: Int?) async throws {
        try await tell(Request(post: "/api/news/seen", .object(["restore": before.map(JSONValue.whole) ?? .null])))
    }

    // MARK: Campaigns

    public func campaigns() async throws -> CampaignsPage { try await ask(Request(get: "/api/campaigns")) }
    public func campaign(_ id: Int) async throws -> CampaignPage { try await ask(Request(get: "/api/campaigns/\(id)")) }

    /// The computer opens the link of the owner's piece and reads it. It can take a while.
    public func readLink(_ url: String) async throws -> LinkContent {
        try await ask(Request(post: "/api/campaigns/read-link", .object(["url": .text(url)])))
    }

    public func create(_ campaign: NewCampaign) async throws -> CreatedCampaign { try await ask(Request(post: "/api/campaigns", campaign.body)) }
    public func choosePeople(for id: Int) async throws -> Started { try await ask(Request(post: "/api/campaigns/\(id)/suggest", .object([:]))) }
    public func writeDrafts(_ what: Drafts, for id: Int) async throws -> Started {
        try await ask(Request(post: "/api/campaigns/\(id)/drafts", .object(what.body)))
    }
    public func campaignOutcome(_ job: String) async throws -> CampaignOutcome? {
        let ended: CampaignJob = try await ask(Request(get: "/api/jobs/\(job)"))
        return ended.result
    }

    @discardableResult
    public func include(_ uid: String, in id: Int) async throws -> Recipient {
        try await ask(Request(post: "/api/campaigns/\(id)/people", .object(["uid": .text(uid)])))
    }
    public func change(_ uid: String, in id: Int, _ change: RecipientChange) async throws -> Recipient {
        try await ask(Request(post: "/api/campaigns/\(id)/people/\(uid)", .object(change.body)))
    }
    public func changeGroup(_ key: String, in id: Int, _ change: GroupMove) async throws -> GroupChange {
        try await ask(Request(post: "/api/campaigns/\(id)/groups", .object(change.body.merging(["key": .text(key)]) { $1 })))
    }

    /// Who said yes to the newsletter: in one campaign, or in all of them.
    public func newsletterFile(_ id: Int?) async throws -> NewsletterFile {
        try await ask(Request(get: id.map { "/api/campaigns/\($0)/substack" } ?? "/api/campaigns/substack"))
    }

    // MARK: The phone itself

    public func catalog(_ language: String) async throws -> Catalog {
        try await ask(Request(get: "/api/i18n", [("lang", language)]))
    }

    public func leave() async throws { try await tell(Request(post: "/api/phone/leave", timeout: 8)) }

    // MARK: Asking

    /// Asks how a work on the computer goes, until it ends. Out of reach for a while, it goes on trying.
    /// Fails when the computer no longer knows the work, or when it is cancelled.
    @MainActor
    func follow<Job: Work>(_ id: String, every pause: Duration, seen: (Job) -> Void, away: (Failure) -> Void) async throws {
        var rest = pause
        while true {
            do {
                let job: Job = try await ask(Request(get: "/api/jobs/\(id)"))
                seen(job)
                if !job.isRunning { return }
                rest = pause
            } catch {
                let failure = Failure(error)
                if error.isCancellation || failure == .removed { throw error }
                if case .refused = failure { throw failure }
                away(failure)
                rest = min(rest * 2, .seconds(10))
            }
            try await Task.sleep(for: rest)
        }
    }

    private func tell(_ request: Request) async throws { _ = try await answer(request) }

    private func ask<T: Model>(_ request: Request) async throws -> T {
        let data = try await answer(request).data
        let decoder = JSONDecoder()
        if let part = try? decoder.decode(Availability.self, from: data), part.available == false { throw Failure.unavailable }
        do {
            return try decoder.decode(T.self, from: data)
        } catch {
            throw Failure.unreadable
        }
    }

    private func answer(_ request: Request) async throws -> Response {
        var left = pauses[...]
        while true {
            let response: Response
            do {
                response = try await send(request)
            } catch Failure.removed {
                await removed()
                throw Failure.removed
            }
            if (200..<300).contains(response.status) { return response }
            let failure = Failure(response)
            if failure == .busy, let pause = left.popFirst() {
                try await Task.sleep(for: pause)
                continue
            }
            if failure == .removed { await removed() }
            throw failure
        }
    }
}

extension Contract {
    /// What the app reads of each answer, by the name of its file in `ios/Contract/`.
    public static var reads: [String: [String: String]] {
        ["home": fields(of: Home.self),
         "reconnect": fields(of: Reconnections.self),
         "this_day": fields(of: ThisDay.self),
         "uncertain_roles": fields(of: UncertainRoles.self),
         "people": fields(of: PeoplePage.self),
         "meta": fields(of: Meta.self),
         "places": fields(of: PlaceFilters.self),
         "lists": fields(of: OwnerLists.self),
         "create_list": fields(of: OwnerList.self),
         "list": fields(of: ListPage.self),
         "list_change": fields(of: OwnerList.self),
         "list_member": fields(of: MemberChange.self),
         "list_suggestions": fields(of: ListSuggestions.self),
         "list_evidence": fields(of: ListEvidence.self),
         "list_addresses": fields(of: LooseAddresses.self),
         "list_link": fields(of: LinkedAddress.self),
         "list_import": fields(of: ImportedAddresses.self),
         "act": fields(of: ActionResult.self),
         "person": fields(of: Person.self),
         "preview": fields(of: Recent.self),
         "judge_life": fields(of: LifeAnswer.self),
         "life_proof": fields(of: Proof.self),
         "circles": fields(of: CirclesPage.self),
         "circle": fields(of: CirclePage.self),
         "companies": fields(of: CompaniesPage.self),
         "company": fields(of: CompanyPage.self),
         "ties": fields(of: TieGraph.self),
         "person_ties": fields(of: PersonTies.self),
         "tie_path": fields(of: TiePath.self),
         "relations": fields(of: RelationQuestions.self),
         "deduced": fields(of: Deductions.self),
         "deductions": fields(of: Deductions.self),
         "places_page": fields(of: PlacesPage.self),
         "world": fields(of: WorldShapes.self),
         "quality": fields(of: Quality.self),
         "comments": fields(of: CommentsPage.self),
         "erase_comment": fields(of: ErasedComment.self),
         "join": fields(of: WayBack.self),
         "separate": fields(of: WayBack.self),
         "this_is_me": fields(of: BecameMe.self),
         "write_story": fields(of: Started.self),
         "preferences": fields(of: Preferences.self),
         "save_preferences": fields(of: SavedPreferences.self),
         "apply_preferences": fields(of: Started.self),
         "own_addresses": fields(of: OwnAddresses.self),
         "say_own_address": fields(of: OwnAddresses.self),
         "life": fields(of: Life.self),
         "life_year": fields(of: LifeYear.self),
         "sources": fields(of: SourcesPage.self),
         "update": fields(of: Started.self),
         "voice_status": fields(of: VoiceStatus.self),
         "news": fields(of: News.self),
         "seen": fields(of: SeenChange.self),
         "campaigns": fields(of: CampaignsPage.self),
         "campaign": fields(of: CampaignPage.self),
         "read_link": fields(of: LinkContent.self),
         "create_campaign": fields(of: CreatedCampaign.self),
         "campaign_work": fields(of: Started.self),
         "campaign_job": fields(of: CampaignJob.self),
         "campaign_person": fields(of: Recipient.self),
         "campaign_group": fields(of: GroupChange.self),
         "newsletter": fields(of: NewsletterFile.self),
         "closeness_map": fields(of: ClosenessMap.self),
         "conversations": fields(of: ConversationsPage.self),
         "conversation": fields(of: Conversation.self),
         "ask": fields(of: Started.self),
         "answer": fields(of: AskJob.self),
         "judge_answer": fields(of: Answer.Verdict.self),
         "marked_questions": fields(of: MarkedQuestions.self),
         "memory": fields(of: MemoryStatus.self),
         "index": fields(of: Started.self),
         "index_job": fields(of: IndexJob.self),
         "review_counts": fields(of: ReviewCounts.self),
         "pairs": fields(of: PairsPage.self),
         "likely": fields(of: LikelyPage.self),
         "who_is": fields(of: WhoIsPage.self),
         "same_name": fields(of: SameNamePage.self),
         "joined": fields(of: JoinedPage.self),
         "decide": fields(of: Decided.self),
         "apply": fields(of: Started.self),
         "map_job": fields(of: MapJob.self),
         "current_job": fields(of: CurrentJob.self),
         "catalog": fields(of: Catalog.self),
         "hello": fields(of: Hello.self),
         "pair": fields(of: PairAnswer.self)]
    }
}
