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
    public func lists() async throws -> [OwnerList] {
        let answer: OwnerLists = try await ask(Request(get: "/api/lists"))
        return answer.lists
    }

    public func createList(_ name: String) async throws -> OwnerList {
        try await ask(Request(post: "/api/lists", .object(["name": .text(name)])))
    }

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

    public func setInList(_ uid: String, list: Int, member: Bool) async throws {
        try await tell(Request(post: "/api/lists/\(list)/member", .object(["uid": .text(uid), "member": .bool(member)])))
    }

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

    // MARK: The phone itself

    public func catalog(_ language: String) async throws -> Catalog {
        try await ask(Request(get: "/api/i18n", [("lang", language)]))
    }

    public func leave() async throws { try await tell(Request(post: "/api/phone/leave", timeout: 8)) }

    // MARK: Asking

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
         "act": fields(of: ActionResult.self),
         "person": fields(of: Person.self),
         "preview": fields(of: Recent.self),
         "judge_life": fields(of: LifeAnswer.self),
         "life_proof": fields(of: Proof.self),
         "conversations": fields(of: ConversationsPage.self),
         "conversation": fields(of: Conversation.self),
         "catalog": fields(of: Catalog.self),
         "hello": fields(of: Hello.self),
         "pair": fields(of: PairAnswer.self)]
    }
}
