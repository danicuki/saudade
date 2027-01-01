import Foundation
import Observation

/// Which computer this phone talks to, if any.
@MainActor @Observable
public final class Session {
    public enum Phase: Sendable, Equatable {
        /// Reading the Keychain.
        case opening
        case unpaired
        case paired
        /// The invented people, with no computer behind.
        case examples
    }

    public private(set) var phase = Phase.opening
    /// The computer said this phone was removed: the pairing screen tells why it is back.
    public private(set) var wasRemoved = false
    /// What the computer says, for the screens. It changes when the computer changes.
    public private(set) var api: API
    /// Goes up at each change of computer, so every screen starts again.
    public private(set) var generation = 0
    public private(set) var catalog = Catalog.portuguese

    public let language: String
    private let vault: any PairingVault
    private let makeTransport: @Sendable (Fingerprint) -> any Transport
    private let examples: @Sendable () -> API
    @ObservationIgnored private var connection: Connection?
    @ObservationIgnored private var askingCatalog = false

    public init(language: String, vault: any PairingVault, examples: @escaping @Sendable () -> API,
                makeTransport: @escaping @Sendable (Fingerprint) -> any Transport) {
        self.language = language
        self.vault = vault
        self.examples = examples
        self.makeTransport = makeTransport
        api = API { _ in throw Failure.unreachable }
    }

    /// Reads the pairing of an earlier day. `fresh`: the app was just installed, so anything the
    /// Keychain still holds is of an earlier installation the person erased.
    /// While the phone is locked nothing can be read: the phase stays `opening`, to be asked again.
    public func open(fresh: Bool = false) {
        guard phase == .opening else { return }
        do {
            if fresh { try vault.erase() }
            if let pairing = try vault.load() {
                use(pairing)
            } else {
                phase = .unpaired
            }
        } catch is VaultLocked {
            return
        } catch {
            phase = .unpaired
        }
    }

    public func pair(_ link: PairingLink, name: String, model: String, patience: Duration = .seconds(20)) async throws {
        let transport = makeTransport(link.fingerprint)
        defer { transport.close() }
        do {
            let found = try await Connection.pair(link, transport: transport, name: name, model: model,
                                                  language: language, patience: patience)
            try vault.save(found.pairing)
            use(found.pairing)
        } catch {
            throw error.isCancellation ? error : Failure(error)
        }
    }

    private func use(_ pairing: Pairing) {
        drop()
        let connection = Connection(pairing: pairing, transport: makeTransport(pairing.fingerprint), vault: vault, language: language)
        self.connection = connection
        api = API(removed: { [weak self] in await self?.forgetRemoved(connection) }) { try await connection.send($0) }
        wasRemoved = false
        phase = .paired
        generation += 1
    }

    /// Ends the connection to the computer in use, if any.
    private func drop() {
        if let connection { Task { await connection.close() } }
        connection = nil
    }

    public func showExamples() {
        drop()
        api = examples()
        phase = .examples
        generation += 1
    }

    /// Gives this phone's key back and forgets the computer. When the computer is not reachable the
    /// phone forgets it all the same (its name stays in the computer's list until removed there).
    /// Returns whether the computer heard it.
    @discardableResult
    public func leave() async -> Bool {
        let heard = phase == .paired ? (try? await api.leave()) != nil : true
        forget()
        return heard
    }

    private func forgetRemoved(_ from: Connection) {
        guard from === connection else { return }   // a late answer of a computer already left
        forget()
        wasRemoved = true
    }

    private func forget() {
        if phase != .examples { try? vault.erase() }
        drop()
        api = API { _ in throw Failure.unreachable }
        catalog = .portuguese
        phase = .unpaired
        generation += 1
    }

    public func networkChanged() async { await connection?.networkChanged() }

    /// Looks for the computer now: which address answers and how it introduces itself.
    public func greet() async throws -> Connection.Status? {
        guard let connection else { return nil }
        do {
            return try await connection.greet()
        } catch Failure.removed {
            forgetRemoved(connection)
            throw Failure.removed
        }
    }

    /// A text of the computer in the person's language. The catalog is fetched the first time a text
    /// needs it; meanwhile the text shows as it came.
    public func text(_ text: ServerText) -> String {
        if text.needsCatalog, language != "pt", catalog.lang != language, !askingCatalog {
            askingCatalog = true
            Task {
                if let found = try? await api.catalog(language), found.lang == language { catalog = found }
                askingCatalog = false
            }
        }
        return text.text(catalog)
    }
}
