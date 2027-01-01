import Foundation

/// The way to the computer: knows its addresses, finds the one that answers and keeps to it until
/// it stops answering or the network changes.
public actor Connection {
    public struct Status: Sendable, Equatable {
        public let address: Address?
        public let addresses: [Address]
        public let hello: Hello?
    }

    private var pairing: Pairing
    private let transport: any Transport
    private let vault: any PairingVault
    private let language: String
    private var current: Address?
    private var hello: Hello?
    private var search: Task<Address, any Error>?

    /// How long one address may take to answer, and how much later the others start than the last
    /// good one.
    static let probeTimeout: TimeInterval = 6
    private let headStart: Duration

    public init(pairing: Pairing, transport: any Transport, vault: any PairingVault, language: String,
                headStart: Duration = .milliseconds(250)) {
        self.pairing = pairing
        self.transport = transport
        self.vault = vault
        self.language = language
        self.headStart = headStart
    }

    public var status: Status { Status(address: current, addresses: pairing.order, hello: hello) }

    /// The phone moved to another network, or came back to the front: look again before the next question.
    public func networkChanged() { current = nil }

    /// Nothing more will be asked of this computer.
    public func close() { transport.close() }

    /// Asks the computer, wherever it is now. A question whose connection was never made is asked
    /// again at another address; one that broke halfway is repeated only when it changes nothing (GET).
    public func send(_ request: Request) async throws -> Response {
        let first = try await address()
        do {
            return try await transport.send(request, to: first, token: pairing.token, language: language)
        } catch let problem as TransportProblem {
            if current == first { current = nil }
            guard problem != .interrupted || request.method == .get else { throw Failure.interrupted }
        }
        try Task.checkCancellation()
        let second = try await address()
        do {
            return try await transport.send(request, to: second, token: pairing.token, language: language)
        } catch let problem as TransportProblem {
            if current == second { current = nil }
            throw problem == .interrupted && request.method == .post ? Failure.interrupted : Failure.unreachable
        }
    }

    /// Looks for the computer now and says how it introduced itself.
    public func greet() async throws -> Status {
        current = nil
        _ = try await address()
        return status
    }

    private func address() async throws -> Address {
        if let current { return current }
        if let search { return try await search.value }
        let looking = Task { try await find() }
        search = looking
        defer { search = nil }
        return try await looking.value
    }

    private func find() async throws -> Address {
        let (token, language) = (pairing.token, language)
        let found = try await Self.first(of: pairing.order, headStart: headStart) { [transport] address in
            try await transport.send(Request(get: "/api/phone/hello", timeout: Self.probeTimeout),
                                     to: address, token: token, language: language)
        }
        if found.response.status == 200 {
            guard let hello = try? JSONDecoder().decode(Hello.self, from: found.response.data) else { throw Failure.unreadable }
            guard hello.api <= Hello.knownAPI else { throw Failure.appTooOld }
            learn(hello, at: found.address)
        } else if case .removed = Failure(found.response) {
            throw Failure.removed
        }
        current = found.address
        return found.address
    }

    private func learn(_ hello: Hello, at address: Address) {
        self.hello = hello
        var fresh = pairing
        let addresses = hello.addresses.compactMap(Address.init)
        if !addresses.isEmpty { fresh.addresses = addresses }
        fresh.lastGood = address
        guard fresh != pairing else { return }
        pairing = fresh
        try? vault.save(fresh)   // not saved this time: the next good answer tries again
    }

    // MARK: Finding the computer among its addresses

    /// Asks every address and keeps the first that answers at all: the certificate already told that
    /// it is the right computer. The first address starts alone for `headStart`.
    static func first(
        of addresses: [Address], headStart: Duration = .zero,
        ask: @escaping @Sendable (Address) async throws -> Response
    ) async throws -> (address: Address, response: Response) {
        enum Outcome: Sendable { case answer(Address, Response), problem(TransportProblem), dropped }
        return try await withThrowingTaskGroup(of: Outcome.self) { group in
            for (place, address) in addresses.enumerated() {
                group.addTask {
                    do {
                        if place > 0, headStart > .zero { try await Task.sleep(for: headStart) }
                        return .answer(address, try await ask(address))
                    } catch let problem as TransportProblem {
                        return .problem(problem)
                    } catch {
                        return .dropped
                    }
                }
            }
            var problems: [TransportProblem] = []
            for try await outcome in group {
                switch outcome {
                case .answer(let address, let response):
                    group.cancelAll()
                    return (address, response)
                case .problem(let problem):
                    problems.append(problem)
                case .dropped:
                    break
                }
            }
            try Task.checkCancellation()
            throw !problems.isEmpty && problems.allSatisfy { $0 == .otherCertificate } ? Failure.otherComputer : Failure.unreachable
        }
    }

    // MARK: Pairing

    /// Trades the code of a pairing link for this phone's own key. All addresses are tried at the same
    /// time; while none answers it keeps trying for `patience`, because the first time iOS asks the
    /// person whether the app may use the local network, and nothing gets through until they answer.
    public static func pair(
        _ link: PairingLink, transport: any Transport, name: String, model: String, language: String,
        patience: Duration = .seconds(20), pause: Duration = .seconds(1)
    ) async throws -> (pairing: Pairing, hello: Hello) {
        let start = ContinuousClock.now
        var address: Address
        while true {
            do {
                address = try await first(of: link.addresses) {
                    try await transport.send(Request(get: "/api/phone/hello", timeout: probeTimeout),
                                             to: $0, token: nil, language: language)
                }.address
                break
            } catch Failure.unreachable where ContinuousClock.now - start < patience {
                try await Task.sleep(for: pause)
            }
        }
        let response: Response
        do {
            response = try await transport.send(
                Request(post: "/api/phone/pair", .object([
                    "v": .whole(1), "code": .text(link.code), "name": .text(name), "model": .text(model),
                ])), to: address, token: nil, language: language)
        } catch let problem as TransportProblem {
            throw Failure(problem)
        }
        guard response.status == 200 else { throw Failure(response) }
        guard let answer = try? JSONDecoder().decode(PairAnswer.self, from: response.data), !answer.token.isEmpty
        else { throw Failure.unreadable }
        guard answer.server.api <= Hello.knownAPI else { throw Failure.appTooOld }
        let told = answer.server.addresses.compactMap(Address.init)
        return (Pairing(token: answer.token, fingerprint: link.fingerprint,
                        addresses: told.isEmpty ? link.addresses : told, lastGood: address), answer.server)
    }
}
