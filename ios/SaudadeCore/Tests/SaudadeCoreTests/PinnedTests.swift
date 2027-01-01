#if canImport(Security) && canImport(CryptoKit)
import Foundation
import Testing
@testable import SaudadeCore

/// The server of ios/ci/tls_server.py, when the workflow started it. The tests of the app use it too.
struct TestServer: Decodable {
    let port: Int
    let stranger: Int
    let fingerprint: String

    static let found: TestServer? = ProcessInfo.processInfo.environment["SAUDADE_TLS"]
        .flatMap { try? Data(contentsOf: URL(fileURLWithPath: $0)) }
        .flatMap { try? JSONDecoder().decode(TestServer.self, from: $0) }
}

/// The real connection, to a server with a certificate nobody signed.
@Suite("The certificate of the pairing", .enabled(if: TestServer.found != nil), .timeLimit(.minutes(1)))
struct PinnedTests {
    let server = TestServer.found!
    var computer: Address { Address("127.0.0.1:\(server.port)")! }
    var stranger: Address { Address("127.0.0.1:\(server.stranger)")! }

    func transport() throws -> PinnedTransport { PinnedTransport(fingerprint: try #require(Fingerprint(server.fingerprint))) }

    @Test func theRightOneAnswersAndTheOtherIsRefused() async throws {
        let transport = try transport()
        defer { transport.close() }
        let answer = try await transport.send(Request(get: "/hi", [("q", "é &")]), to: computer, token: "test-token", language: "pt")
        #expect(answer.status == 200)
        let body = try JSONDecoder().decode([String: JSONValue].self, from: answer.data)
        #expect(body["lang"] == .text("pt") && body["path"] == .text("/hi?q=%C3%A9%20%26"))
        await #expect(throws: TransportProblem.otherCertificate) {
            try await transport.send(Request(get: "/hi"), to: stranger, token: "test-token", language: "pt")
        }
    }

    @Test func nothingIsKeptAndNothingIsFollowed() async throws {
        let transport = try transport()
        defer { transport.close() }
        _ = try await transport.send(Request(get: "/hi"), to: computer, token: "test-token", language: "en")
        let again = try await transport.send(Request(get: "/hi"), to: computer, token: "test-token", language: "en")
        #expect(try JSONDecoder().decode([String: JSONValue].self, from: again.data)["cookie"] == .null)
        #expect(try await transport.send(Request(get: "/away"), to: computer, token: "test-token", language: "en").status == 302)
    }

    @Test func nobodyThere() async throws {
        let transport = try transport()
        defer { transport.close() }
        await #expect(throws: TransportProblem.notReached) {
            try await transport.send(Request(get: "/hi"), to: Address("127.0.0.1:9")!, token: nil, language: "en")
        }
    }

    @Test func pairsPastAStranger() async throws {
        let transport = try transport()
        defer { transport.close() }
        let link = try PairingLink("saudade://pair?v=1&a=\(stranger),\(computer)&f=\(server.fingerprint)&c=good")
        let found = try await Connection.pair(link, transport: transport, name: "Phone", model: "", language: "en")
        #expect(found.pairing.token == "test-token" && found.pairing.lastGood == computer && found.hello.name == "Test computer")
        let used = try PairingLink("saudade://pair?v=1&a=\(computer)&f=\(server.fingerprint)&c=used")
        await #expect(throws: Failure.refused(text: "This code is no longer good.", code: "pair")) {
            try await Connection.pair(used, transport: transport, name: "Phone", model: "", language: "en")
        }
    }
}
#endif
