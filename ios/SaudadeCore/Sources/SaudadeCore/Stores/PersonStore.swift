import Foundation
import Observation

/// One person's page.
@MainActor @Observable
public final class PersonStore {
    /// The address of the page. It follows the person when two pages became one.
    public private(set) var uid: String
    public let person = Loader<Person>()
    public let preview = Loader<Recent>()
    /// What the computer does about this person and takes a while: putting the people together, the story.
    public let work: MapWork
    /// What the model was asked for the last time and did not write.
    public private(set) var unwritten: Writing?
    public let api: API
    /// What was joined and separated here and not applied yet: for each, what takes it back.
    private var decisions: [[JSONValue]] = []

    /// What the local model writes about a person.
    public enum Writing: Sendable { case story, topics }

    public init(uid: String, api: API, pause: Duration = .seconds(1)) {
        self.uid = uid
        self.api = api
        work = MapWork(api: api, pause: pause)
    }

    public func load() async {
        await loadPerson()
        await preview.load { [api, uid] in try await api.preview(uid) }
        await findWork()
    }

    public var canTakeBack: Bool { !decisions.isEmpty }

    private func loadPerson() async {
        await person.load { [api, uid] in try await api.person(uid) }
        guard let found = person.value else { return }
        if !found.uid.isEmpty { uid = found.uid }
        if !found.said.isPending { decisions = [] }
    }

    /// Does something to the person and shows the page as the computer has it now.
    public func change(_ work: @Sendable (API, String) async throws -> Void) async throws {
        try await work(api, uid)
        await loadPerson()
    }

    /// An action with a way back: returns what undoes it.
    public func act(_ action: API.Action) async throws -> [JSONValue] {
        let result = try await api.act(action, on: [uid])
        await loadPerson()
        return result.undo
    }

    public func undo(_ items: [JSONValue]) async throws {
        try await api.undo(items)
        await loadPerson()
    }

    // MARK: Who is who

    /// Two pages are one person. Both pages stay as they are until the people are put together again.
    public func join(with other: String) async throws {
        decisions.append(try await api.join(uid, with: other).undo)
        await loadPerson()
    }

    public func separate(_ identities: [Person.Identity]) async throws {
        decisions.append(try await api.separate(identities, from: uid).undo)
        await loadPerson()
    }

    /// Takes back the last join or separation made here, while it is not applied.
    public func takeBack() async throws {
        guard let last = decisions.last else { return }
        try await api.undoDecisions(last)
        decisions.removeLast()
        await loadPerson()
    }

    /// Puts the people together again with what was joined and separated here.
    public func applyPending() async throws {
        let uids = [uid] + (person.value?.said.pendingJoins ?? []).map(\.uid)
        work.atEnd = { [weak self] in await self?.load() }
        try await work.start { try await $0.rebuild(uids) }
        decisions = []
    }

    /// The addresses become the owner's, and the page goes away when the people are put together again.
    public func becomeMe() async throws {
        let became = try await api.thisIsMe(uid)
        let uid = uid
        work.atEnd = { [weak self] in await self?.load() }
        try await work.start { try await $0.rebuild([uid], readsOwnerAgain: became.emails > 0) }
        decisions = []
    }

    // MARK: The story

    /// Asks the local model for the story, in the language of the computer's answers.
    public func writeStory() async throws {
        let uid = uid
        unwritten = nil
        work.atEnd = { [weak self] in await self?.storyEnded() }
        try await work.start { try await $0.writeStory(uid) }
    }

    private func storyEnded() async {
        if case .done = work.outcome, work.result?.stories == 0 { miss(.story) }
        await loadPerson()
    }

    private func miss(_ writing: Writing) {
        unwritten = writing
        work.outcome = .failed("")
    }

    /// Asks the local model for the names of the topics in the language of the app. It does all the
    /// topics of the map, so it can take long.
    public func rewriteTopics() async throws {
        unwritten = nil
        endTopics()
        try await work.start { try await $0.rewriteTopics() }
    }

    private func endTopics() {
        let before = person.value?.said.topicsInOtherLanguage ?? 0
        work.atEnd = { [weak self] in
            await self?.loadPerson()
            guard let self, case .done = work.outcome else { return }
            if before > 0, person.value?.said.topicsInOtherLanguage == before { miss(.topics) }
        }
    }

    /// Goes on with a work about this page that was started before, here or on the computer.
    private func findWork() async {
        guard !work.isRunning else { return }
        let (isPending, inOtherLanguage) = (person.value?.said.isPending == true, person.value?.said.topicsInOtherLanguage ?? 0)
        await work.look { [weak self, uid] job in
            switch job.about?.kind {
            case "story" where job.about?.uid == uid: self?.work.atEnd = { [weak self] in await self?.storyEnded() }
            case "rebuild" where isPending: self?.work.atEnd = { [weak self] in await self?.load() }
            case "topics_rewrite" where inOtherLanguage > 0: self?.endTopics()
            default: return false
            }
            return true
        }
    }

    /// Saves only what the person changed in the form, one thing at a time. When one fails the ones
    /// before it stay saved, and the page shows them.
    public func save(_ edit: PersonEdit) async throws {
        let steps = edit.changes
        do {
            for step in steps { try await step(api, uid) }
        } catch {
            await loadPerson()
            throw error
        }
        if !steps.isEmpty { await loadPerson() }
    }
}

extension PersonStore: Hashable {
    public nonisolated static func == (one: PersonStore, other: PersonStore) -> Bool { one === other }
    public nonisolated func hash(into hasher: inout Hasher) { hasher.combine(ObjectIdentifier(self)) }
}

/// Which addresses of a page are somebody else's. At least one stays.
public struct Separation: Sendable, Equatable {
    public let identities: [Person.Identity]
    public private(set) var picked: Set<String> = []

    public init(_ identities: [Person.Identity]) { self.identities = identities }

    public mutating func toggle(_ identity: Person.Identity) {
        if picked.remove(identity.id) == nil { picked.insert(identity.id) }
    }

    public var leaving: [Person.Identity] { identities.filter { picked.contains($0.id) } }
    public var isReady: Bool { !leaving.isEmpty && leaving.count < identities.count }
}

/// The form where the owner has the last word about a person: name, place, gender, roles and note.
public struct PersonEdit: Sendable, Equatable {
    public var name: String
    public var place: String
    /// "f", "m" or "none".
    public var gender: String
    /// true: now; false: before.
    public var roles: [RoleCode: Bool]
    public var note: String

    private let before: Before

    private struct Before: Sendable, Equatable {
        let name: String
        let place: String
        let gender: String
        let roles: [RoleCode: Bool]
        let note: String
        let saidRoles: Bool
    }

    public init(_ person: Person) {
        name = person.name
        place = person.said.place?.label ?? ""
        gender = person.said.gender?.code ?? "none"
        note = person.said.owner?.note ?? ""
        let word = person.said.owner
        let said = word.map { !$0.roles.isEmpty || $0.none } ?? false
        // What the owner said; when nothing, what the computer guesses, ready to confirm.
        roles = said
            ? Self.roles((word?.roles ?? [:]).map { ($0.key, $0.value != "passado") })
            : Self.roles(person.roles.filter { $0.source == "model" }.map { ($0.tag, !$0.isPast) })
        before = Before(name: name, place: place, gender: gender, roles: roles, note: note, saidRoles: said)
    }

    private static func roles(_ pairs: [(String, Bool)]) -> [RoleCode: Bool] {
        var out: [RoleCode: Bool] = [:]
        for (code, now) in pairs { if let role = RoleCode(rawValue: code) { out[role] = now } }
        return out
    }

    /// The roles shown are the computer's guess: nothing was confirmed by the owner yet.
    public var rolesAreGuess: Bool { !before.saidRoles && roles == before.roles && !roles.isEmpty }
    /// The owner confirms the guess as it is.
    public var confirmsRoles = false

    public var hasChanges: Bool { !changes.isEmpty }

    var changes: [@Sendable (API, String) async throws -> Void] {
        var out: [@Sendable (API, String) async throws -> Void] = []
        let name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        let place = place.trimmingCharacters(in: .whitespacesAndNewlines)
        let note = note.trimmingCharacters(in: .whitespacesAndNewlines)
        let (gender, roles) = (gender, roles)
        if name != before.name { out.append { try await $0.rename($1, to: name) } }
        if place != before.place { out.append { try await $0.setPlace($1, place.isEmpty ? .unknown : .lives(place)) } }
        if gender != before.gender { out.append { try await $0.setGender($1, gender) } }
        if roles != before.roles || confirmsRoles { out.append { try await $0.setRoles($1, roles) } }
        if note != before.note { out.append { try await $0.setNote($1, note) } }
        return out
    }
}
