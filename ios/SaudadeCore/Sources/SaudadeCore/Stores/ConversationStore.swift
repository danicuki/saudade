import Foundation
import Observation

/// The list of conversations.
public typealias MessagesStore = SearchStore<MessagesQuery>

/// Which part of a conversation to ask for.
public struct ConversationPart: Sendable, Equatable {
    public enum Place: Sendable, Equatable {
        case latest
        /// Around a message or a moment: "seconds:id".
        case around(String)
        case month(String)
        case before(String)
        case after(String)
    }

    public var place = Place.latest
    public var words = ""
    public var voice = MessagesQuery.Voice.all
    /// In an email conversation with several people, the one it was opened from.
    public var person: String?
    public var everyone = false

    public init(place: Place = .latest, words: String = "", voice: MessagesQuery.Voice = .all, person: String? = nil, everyone: Bool = false) {
        (self.place, self.words, self.voice, self.person, self.everyone) = (place, words, voice, person, everyone)
    }
}

/// One conversation being read: the messages around the person, and the ones found in it. The screen
/// draws all of them at once, so there are never more than `most`: going on one way, the other end
/// is let go and asked for again when needed.
@MainActor @Observable
public final class ConversationStore {
    public let id: String
    /// The last answer, for who the conversation is with.
    public private(set) var about: Conversation?
    public private(set) var messages: [Message] = []
    public private(set) var hits: [Conversation.Hit] = []
    public private(set) var hitCount = 0
    /// The place of the message shown among the ones found.
    public private(set) var hit = 0
    /// Another part of the conversation came to the screen: it starts again at `visible`.
    public private(set) var turn = 0
    /// It starts at its last message, not at a message in the middle of the screen.
    public private(set) var startsAtEnd = true
    /// The message in the middle of the screen. The store sets it to bring one into view, and the
    /// screen as the person scrolls: near an end, more messages are asked for.
    public var visible: Int? {
        didSet { if visible != oldValue { reachForMore() } }
    }
    public private(set) var failure: Failure?
    public private(set) var isLoading = false
    public private(set) var isLoadingEarlier = false
    public private(set) var isLoadingLater = false
    public private(set) var showsEveryone = false

    /// Words to find in this conversation.
    public var words: String {
        didSet {
            guard words != oldValue else { return }
            search(after: words.isEmpty ? .zero : typingRest)
        }
    }

    private let api: API
    private let person: String?
    private let voice: MessagesQuery.Voice
    private let typingRest: Duration
    private let most: Int
    /// The moment to open at, in seconds since 1970.
    private let opening: Int?
    @ObservationIgnored private var earlier: String?
    @ObservationIgnored private var later: String?
    @ObservationIgnored private var asking: Task<Void, Never>?

    public init(id: String, api: API, words: String = "", person: String? = nil, voice: MessagesQuery.Voice = .all, at: Int? = nil,
                typingRest: Duration = .milliseconds(300), most: Int = 180) {
        self.id = id
        self.api = api
        self.words = words
        self.person = person
        self.voice = voice
        self.typingRest = typingRest
        self.most = most
        opening = at
    }

    public var hasEarlier: Bool { earlier != nil }
    public var hasLater: Bool { later != nil }
    /// Looking for words or for voice messages: there is something to step through.
    public var isSeeking: Bool { !words.trimmingCharacters(in: .whitespaces).isEmpty || voice != .all }
    /// The message found that the person is at.
    public var found: Int? { isSeeking && hits.indices.contains(hit) ? hits[hit].id : nil }

    public func open() async {
        show(opening.map { .around("\($0):0") } ?? .latest, rest: .zero)
        await asking?.value
    }

    public func openIfNeeded() async {
        if about == nil, asking == nil { await open() }
    }

    private func search(after rest: Duration) { show(.latest, rest: rest) }

    public func go(toMonth month: String) { show(.month(month), rest: .zero) }

    /// Shows also the messages with other people, or only the ones with the person it was opened from.
    public func show(everyone: Bool) {
        showsEveryone = everyone
        show(.latest, rest: .zero)
    }

    /// The next message found, or the one before; after the last comes the first.
    public func step(_ distance: Int) {
        guard !hits.isEmpty else { return }
        hit = ((hit + distance) % hits.count + hits.count) % hits.count
        let found = hits[hit]
        if messages.contains(where: { $0.id == found.id }) {
            asking?.cancel()   // another part may be on its way, from a tap a moment ago
            finishLoading()
            visible = found.id
        } else {
            show(.around("\(found.time):\(found.id)"), rest: .zero)
        }
    }

    private func reachForMore() {
        guard failure == nil, !isLoading, let place = messages.firstIndex(where: { $0.id == visible }) else { return }
        if place < Self.reach { loadEarlier() } else if place >= messages.count - Self.reach { loadLater() }
    }

    private static let reach = 10

    private func part(_ place: ConversationPart.Place) -> ConversationPart {
        ConversationPart(place: place, words: words.trimmingCharacters(in: .whitespacesAndNewlines), voice: voice, person: person, everyone: showsEveryone)
    }

    /// Puts another part of the conversation on the screen.
    private func show(_ place: ConversationPart.Place, rest: Duration) {
        asking?.cancel()
        isLoading = true
        isLoadingEarlier = false
        isLoadingLater = false
        asking = Task { [api, id] in
            do {
                if rest > .zero { try await Task.sleep(for: rest) }
                let answer = try await api.conversation(id, part(place))
                try Task.checkCancellation()
                take(answer, place)
                finish(nil)
            } catch {
                finish(error)
            }
        }
    }

    private func take(_ answer: Conversation, _ place: ConversationPart.Place) {
        about = answer
        turn += 1
        messages = answer.messages
        earlier = answer.earlier
        later = answer.later
        hits = answer.hits
        hitCount = answer.hitCount
        hit = hits.firstIndex { $0.id == answer.focus } ?? min(hit, max(0, hits.count - 1))
        if place == .latest, let first = hits.first, isSeeking {
            hit = 0
            visible = first.id
        } else if case .around(let cursor) = place, let moment = Int(cursor.prefix { $0 != ":" }) {
            // The message itself, or the first one from that moment on.
            visible = (answer.messages.first { $0.id == answer.focus } ?? answer.messages.first { $0.time >= moment } ?? answer.messages.last)?.id
        } else if case .month = place {
            visible = answer.focus ?? answer.messages.first?.id
        } else {
            visible = nil
        }
        startsAtEnd = visible == nil
    }

    public func loadEarlier() {
        guard let cursor = earlier, !isLoading, !isLoadingEarlier, !isLoadingLater else { return }
        isLoadingEarlier = true
        add(.before(cursor))
    }

    public func loadLater() {
        guard let cursor = later, !isLoading, !isLoadingEarlier, !isLoadingLater else { return }
        isLoadingLater = true
        add(.after(cursor))
    }

    /// Joins the messages before or after the ones on the screen.
    private func add(_ place: ConversationPart.Place) {
        asking = Task { [api, id] in
            do {
                var part = part(place)
                (part.words, part.voice) = ("", .all)   // what was found is known already
                let answer = try await api.conversation(id, part)
                try Task.checkCancellation()
                let here = Set(messages.map(\.id))
                let fresh = answer.messages.filter { !here.contains($0.id) }
                if case .before = place {
                    messages = fresh + messages
                    earlier = fresh.isEmpty ? nil : answer.earlier
                    if messages.count > most {
                        messages.removeLast(messages.count - most)
                        later = messages.last.map(Self.cursor)
                    }
                } else {
                    messages += fresh
                    later = fresh.isEmpty ? nil : answer.later
                    if messages.count > most {
                        messages.removeFirst(messages.count - most)
                        earlier = messages.first.map(Self.cursor)
                    }
                }
                finish(nil)
            } catch {
                finish(error)
            }
        }
    }

    /// The place of a message, as the computer writes it.
    private static func cursor(_ message: Message) -> String { "\(message.time):\(message.id)" }

    private func finish(_ error: (any Error)?) {
        guard !Task.isCancelled else { return }
        if let error {
            guard !error.isCancellation else { return }
            failure = Failure(error)
        } else {
            failure = nil
        }
        finishLoading()
    }

    private func finishLoading() {
        isLoading = false
        isLoadingEarlier = false
        isLoadingLater = false
    }
}
