import Foundation
import Observation

/// One person's page.
@MainActor @Observable
public final class PersonStore {
    /// The address of the page. It follows the person when two pages became one.
    public private(set) var uid: String
    public let person = Loader<Person>()
    public let preview = Loader<Preview>()
    private let api: API

    public init(uid: String, api: API) {
        self.uid = uid
        self.api = api
    }

    public func load() async {
        await loadPerson()
        await preview.load { [api, uid] in try await api.preview(uid) }
    }

    private func loadPerson() async {
        await person.load { [api, uid] in try await api.person(uid) }
        if let found = person.value, !found.uid.isEmpty { uid = found.uid }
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
