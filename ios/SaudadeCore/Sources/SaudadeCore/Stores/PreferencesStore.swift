import Foundation
import Observation

/// The owner's rules. Each change is saved at once, one after the other; what the change touches in
/// the results is worked out again when the owner says so.
@MainActor @Observable
public final class PreferencesStore {
    public let page = Loader<Preferences>()
    public let own = Loader<OwnAddresses>()
    public let work: MapWork
    /// What the changes of this visit still need.
    public private(set) var steps: [SavedPreferences.Step] = []
    /// The addresses changed in this visit, or the computer says people do not follow them yet.
    public private(set) var ownNeedsApply = false
    /// Why the last change was not saved. The screen says it and clears it.
    public var trouble: Failure?
    private let api: API
    private var waiting: [String: JSONValue] = [:]
    @ObservationIgnored private var last: Task<Void, Never>?

    public init(api: API, pause: Duration = .seconds(1)) {
        self.api = api
        work = MapWork(api: api, pause: pause)
    }

    public func load() async {
        async let addresses: Void = loadOwn()
        await page.load { [api] in try await api.preferences() }
        if let job = page.value?.job, job.isRunning, job.id != work.ended { work.watch(job.id) }
        await addresses
    }

    // MARK: One preference

    /// As it was left on the screen, also while it is being saved.
    public func value(_ setting: Preferences.Setting) -> JSONValue { waiting[setting.key] ?? setting.value }

    /// A switch of the screen, by the key of its preference.
    public subscript(isOn key: String) -> Bool {
        get { (waiting[key] ?? page.value?.setting(key)?.value) == .bool(true) }
        set { touch(key, .bool(newValue)) }
    }

    /// The one chosen, by the key of its preference.
    public subscript(chosen key: String) -> String {
        get { (waiting[key] ?? page.value?.setting(key)?.value)?.texts.first ?? "" }
        set { touch(key, .text(newValue)) }
    }

    private func touch(_ key: String, _ value: JSONValue) {
        guard (waiting[key] ?? page.value?.setting(key)?.value) != value else { return }
        waiting[key] = value
        let before = last
        last = Task {
            await before?.value
            // A later touch on the same one speaks for both.
            guard waiting[key] == value else { return }
            do { try await save(key, value) } catch { trouble = Failure(error) }
            if waiting[key] == value { waiting[key] = nil }
        }
    }

    public func save(_ key: String, _ value: JSONValue) async throws {
        let saved = try await api.savePreferences([key: value])
        page.set(saved.preferences)
        steps.append(contentsOf: saved.steps.filter { step in !steps.contains { $0.key == step.key } })
    }

    // MARK: What follows

    /// Works out again what the changes touch. The list goes away when it ended well.
    public func apply() async throws {
        let asked = steps.map(\.key)
        guard !asked.isEmpty else { return }
        work.atEnd = { [weak self] in
            guard let self, case .done = work.outcome else { return }
            steps.removeAll { asked.contains($0.key) }
        }
        try await work.start { try await $0.applyPreferences(asked) }
    }

    // MARK: The owner's addresses

    private func loadOwn() async {
        await own.load { [api] in try await api.ownAddresses() }
        if own.value?.needsApply == true { ownNeedsApply = true }
    }

    /// One or several, separated by spaces, commas or lines. Gives how many were not in the list.
    public func addOwn(_ emails: String) async throws -> Int {
        let before = Set((own.value?.addresses(.mine) ?? []).map(\.email))
        let now = try await api.addOwnAddresses(emails)
        own.set(now)
        ownNeedsApply = true
        return now.addresses(.mine).count { !before.contains($0.email) }
    }

    public func say(_ address: OwnAddresses.Address, isMine: Bool) async throws {
        own.set(try await api.say(ownAddress: address.email, isMine: isMine))
        ownNeedsApply = true
    }

    public func applyOwn() async throws {
        work.atEnd = { [weak self] in
            guard let self, case .done = work.outcome else { return }
            ownNeedsApply = false
            await loadOwn()
        }
        try await work.start { try await $0.applyOwnAddresses() }
    }

    /// For the tests: everything touched so far is saved.
    func settled() async { await last?.value }
}

/// The screens of one group or one preference work on the same store.
extension PreferencesStore: Hashable {
    public nonisolated static func == (one: PreferencesStore, other: PreferencesStore) -> Bool { one === other }
    public nonisolated func hash(into hasher: inout Hasher) { hasher.combine(ObjectIdentifier(self)) }
}
