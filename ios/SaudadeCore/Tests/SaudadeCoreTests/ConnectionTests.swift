import Foundation
import Testing
@testable import SaudadeCore

/// A computer that is not there: each test says what every address does.
final class FakeTransport: Transport, @unchecked Sendable {
    typealias Act = @Sendable (Request, Address, String?) async throws -> Response
    private let lock = NSLock()
    private var act: Act
    private var log: [String] = []

    init(_ act: @escaping Act) { self.act = act }

    var asked: [String] { lock.withLock { log } }
    func become(_ act: @escaping Act) { lock.withLock { self.act = act } }
    func forget() { lock.withLock { log = [] } }

    func send(_ request: Request, to address: Address, token: String?, language: String) async throws -> Response {
        let act = lock.withLock {
            log.append("\(request.method.rawValue) \(address.host) \(request.target)")
            return self.act
        }
        return try await act(request, address, token)
    }
}

func json(_ status: Int, _ text: String) -> Response { Response(status: status, data: Data(text.utf8)) }
func json(_ text: String) -> Response { json(200, text) }
let hello = #"{"api": 1, "version": "0.2.0", "name": "Desk", "lang": "en", "demo": false, "addresses": ["10.0.0.2:8768", "100.64.0.5:8768"]}"#
let home = Address("10.0.0.2:8768")!
let away = Address("100.64.0.5:8768")!

func paired(_ transport: FakeTransport, vault: MemoryVault = MemoryVault(), lastGood: Address? = nil) -> Connection {
    Connection(pairing: Pairing(token: "key", fingerprint: Fingerprint(print43)!, addresses: [home, away], lastGood: lastGood),
               transport: transport, vault: vault, language: "en", headStart: .milliseconds(20))
}

@Suite("Finding the computer", .timeLimit(.minutes(1)))
struct ConnectionTests {
    @Test func theAddressThatAnswersIsKept() async throws {
        let transport = FakeTransport { request, address, _ in
            guard address == away else { throw TransportProblem.notReached }
            return request.path == "/api/phone/hello" ? json(hello) : json("{}")
        }
        let vault = MemoryVault()
        let connection = paired(transport, vault: vault)
        _ = try await connection.send(Request(get: "/api/home"))
        #expect(vault.load()?.lastGood == away)
        transport.forget()
        _ = try await connection.send(Request(get: "/api/meta"))
        #expect(transport.asked == ["GET 100.64.0.5 /api/meta"])   // no new search
        #expect(await connection.status.hello?.name == "Desk")
    }

    @Test func theLastGoodAddressGoesFirst() async throws {
        let transport = FakeTransport { request, _, _ in request.path == "/api/phone/hello" ? json(hello) : json("{}") }
        _ = try await paired(transport, lastGood: away).send(Request(get: "/api/home"))
        #expect(transport.asked == ["GET 100.64.0.5 /api/phone/hello", "GET 100.64.0.5 /api/home"])
    }

    @Test func newAddressesAreLearnt() async throws {
        let other = hello.replacingOccurrences(of: "10.0.0.2", with: "192.168.7.7")
        let transport = FakeTransport { _, _, _ in json(other) }
        let vault = MemoryVault()
        _ = try await paired(transport, vault: vault).greet()
        #expect(vault.load()?.addresses.map(\.host) == ["192.168.7.7", "100.64.0.5"])
    }

    @Test func leavingHomeFindsTheOtherAddress() async throws {
        let transport = FakeTransport { request, _, _ in request.path == "/api/phone/hello" ? json(hello) : json("{}") }
        let connection = paired(transport, lastGood: home)
        _ = try await connection.send(Request(get: "/api/home"))
        transport.become { request, address, _ in
            guard address == away else { throw TransportProblem.notReached }
            return request.path == "/api/phone/hello" ? json(hello) : json(#"{"away": true}"#)
        }
        let answer = try await connection.send(Request(post: "/api/people/batch"))   // never sent before: safe to ask again
        #expect(String(decoding: answer.data, as: UTF8.self).contains("away"))
    }

    @Test func aChangeCutHalfwayIsNotRepeated() async throws {
        let transport = FakeTransport { request, _, _ in
            if request.path == "/api/phone/hello" { return json(hello) }
            throw TransportProblem.interrupted
        }
        let connection = paired(transport)
        await #expect(throws: Failure.interrupted) { try await connection.send(Request(post: "/api/people/batch")) }
        #expect(transport.asked.filter { $0.contains("batch") }.count == 1)
        transport.forget()
        await #expect(throws: Failure.unreachable) { try await connection.send(Request(get: "/api/home")) }
        #expect(transport.asked.filter { $0.contains("home") }.count == 2)   // a question may be asked again
    }

    @Test func aStrangerWithTheSameAddressIsPassedOver() async throws {
        let transport = FakeTransport { request, address, _ in
            guard address == away else { throw TransportProblem.otherCertificate }
            return request.path == "/api/phone/hello" ? json(hello) : json("{}")
        }
        _ = try await paired(transport, lastGood: home).send(Request(get: "/api/home"))
        transport.become { _, _, _ in throw TransportProblem.otherCertificate }
        await #expect(throws: Failure.otherComputer) { try await paired(transport).send(Request(get: "/api/home")) }
        transport.become { _, address, _ in throw address == home ? TransportProblem.otherCertificate : .notReached }
        await #expect(throws: Failure.unreachable) { try await paired(transport).send(Request(get: "/api/home")) }
    }

    @Test func manyQuestionsAtOnceSearchOnce() async throws {
        let transport = FakeTransport { request, _, _ in
            try await Task.sleep(for: .milliseconds(30))
            return request.path == "/api/phone/hello" ? json(hello) : json("{}")
        }
        let connection = paired(transport, lastGood: home)
        try await withThrowingTaskGroup(of: Void.self) { group in
            for n in 0..<5 { group.addTask { _ = try await connection.send(Request(get: "/api/\(n)")) } }
            try await group.waitForAll()
        }
        #expect(transport.asked.filter { $0.contains("10.0.0.2 /api/phone/hello") }.count == 1)
    }

    @Test func removedNewerAndBusyAreTold() async throws {
        let transport = FakeTransport { _, _, _ in json(401, #"{"error": "removed", "code": "key"}"#) }
        await #expect(throws: Failure.removed) { try await paired(transport).greet() }
        transport.become { _, _, _ in json(hello.replacingOccurrences(of: #""api": 1"#, with: #""api": 2"#)) }
        await #expect(throws: Failure.appTooOld) { try await paired(transport).greet() }
        transport.become { request, _, _ in request.path == "/api/phone/hello" ? json(503, "{}") : json("{}") }
        _ = try await paired(transport).send(Request(get: "/api/home"))   // busy, but there
    }
}

@Suite("Pairing with the computer", .timeLimit(.minutes(1)))
struct PairTests {
    let link = try! PairingLink("saudade://pair?v=1&a=10.0.0.2:8768,100.64.0.5:8768&f=\(print43)&c=once")

    @Test func theCodeGoesOnceToTheOneThatAnswers() async throws {
        let transport = FakeTransport { request, address, token in
            #expect(token == nil)
            guard address == away else { throw TransportProblem.notReached }
            guard request.path == "/api/phone/pair" else { return json(401, #"{"code": "key"}"#) }
            let body = try JSONDecoder().decode([String: JSONValue].self, from: request.body ?? Data())
            #expect(body == ["v": .whole(1), "code": .text("once"), "name": .text("Phone"), "model": .text("iPhone16,1")])
            return json(#"{"token": "new", "device": {"id": "1", "name": "Phone"}, "server": \#(hello)}"#)
        }
        let found = try await Connection.pair(link, transport: transport, name: "Phone", model: "iPhone16,1", language: "en")
        #expect(found.pairing.token == "new")
        #expect(found.pairing.lastGood == away)
        #expect(found.hello.version == "0.2.0")
        #expect(transport.asked.filter { $0.hasPrefix("POST") } == ["POST 100.64.0.5 /api/phone/pair"])
    }

    @Test func itWaitsWhileIOSAsksAboutTheLocalNetwork() async throws {
        let start = ContinuousClock.now
        let transport = FakeTransport { request, _, _ in
            guard ContinuousClock.now - start > .milliseconds(120) else { throw TransportProblem.notReached }
            return request.method == .get ? json(401, "{}") : json(#"{"token": "new", "server": \#(hello)}"#)
        }
        let found = try await Connection.pair(link, transport: transport, name: "", model: "", language: "en", pause: .milliseconds(40))
        #expect(found.pairing.token == "new")
    }

    @Test func aCodeAlreadyUsed() async throws {
        let transport = FakeTransport { request, _, _ in
            request.method == .get ? json(401, "{}") : json(403, #"{"error": "This code is no longer good.", "code": "pair"}"#)
        }
        await #expect(throws: Failure.refused(text: "This code is no longer good.", code: "pair")) {
            try await Connection.pair(link, transport: transport, name: "", model: "", language: "en")
        }
        transport.become { _, _, _ in throw TransportProblem.notReached }
        await #expect(throws: Failure.unreachable) {
            try await Connection.pair(link, transport: transport, name: "", model: "", language: "en", patience: .zero)
        }
    }
}

@Suite("Session", .timeLimit(.minutes(1)))
@MainActor struct SessionTests {
    nonisolated static let answers = FakeTransport { request, _, _ in
        switch request.path {
        case "/api/phone/hello": json(hello)
        case "/api/phone/pair": json(#"{"token": "new", "server": \#(hello)}"#)
        default: json(401, #"{"error": "removed", "code": "key"}"#)
        }
    }

    func session(_ vault: MemoryVault, _ transport: FakeTransport = answers) -> Session {
        Session(language: "en", vault: vault, examples: { Examples(folder: Files.contract).api }) { _ in transport }
    }

    @Test func pairsKeepsAndIsRemoved() async throws {
        let vault = MemoryVault()
        let session = session(vault)
        session.open()
        #expect(session.phase == .unpaired)
        try await session.pair(PairTests().link, name: "Phone", model: "")
        #expect(session.phase == .paired && vault.load()?.token == "new" && !session.wasRemoved)
        await #expect(throws: Failure.removed) { try await session.api.home() }
        #expect(session.phase == .unpaired && session.wasRemoved && vault.load() == nil)
    }

    @Test func aNewInstallationForgetsTheOldKey() {
        let vault = MemoryVault(Pairing(token: "old", fingerprint: Fingerprint(print43)!, addresses: [home]))
        session(vault).open(fresh: true)
        #expect(vault.load() == nil)
    }

    @Test func aLockedPhoneIsNotAnUnpairedOne() {
        final class Shut: PairingVault, @unchecked Sendable {
            var isShut = true
            func load() throws -> Pairing? {
                if isShut { throw VaultLocked() }
                return Pairing(token: "key", fingerprint: Fingerprint(print43)!, addresses: [home])
            }
            func save(_ pairing: Pairing) {}
            func erase() {}
        }
        let vault = Shut()
        let session = Session(language: "en", vault: vault, examples: { Examples(folder: Files.contract).api }) { _ in SessionTests.answers }
        session.open()
        #expect(session.phase == .opening)
        vault.isShut = false
        session.open()
        #expect(session.phase == .paired)
    }

    @Test func leavingWorksWithTheComputerOff() async {
        let vault = MemoryVault(Pairing(token: "old", fingerprint: Fingerprint(print43)!, addresses: [home]))
        let session = session(vault, FakeTransport { _, _, _ in throw TransportProblem.notReached })
        session.open()
        #expect(session.phase == .paired)
        #expect(await session.leave() == false)
        #expect(session.phase == .unpaired && vault.load() == nil)
    }

    @Test func theExamplesTouchNoPairing() async throws {
        let pairing = Pairing(token: "old", fingerprint: Fingerprint(print43)!, addresses: [home])
        let vault = MemoryVault(pairing)
        let session = session(vault)
        session.showExamples()
        #expect(try await session.api.home().people.total > 0)
        await session.leave()
        #expect(vault.load() == pairing && session.phase == .unpaired)
    }
}

/// What was sent, in order.
actor Sent {
    var bodies: [[String: JSONValue]] = []
    func add(_ body: [String: JSONValue]) { bodies.append(body) }
}

/// How many times each path was asked for.
actor Count {
    private var times: [String: Int] = [:]
    func one(_ path: String) -> Int {
        times[path, default: 0] += 1
        return times[path] ?? 0
    }
    func of(_ path: String) -> Int { times[path] ?? 0 }
}
