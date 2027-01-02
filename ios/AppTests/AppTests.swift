import AVFoundation
import Foundation
import SaudadeCore
import Testing
@testable import Saudade

@Suite("What the app carries")
struct BundleTests {
    @Test func theExamplesAreInside() async throws {
        let api = Examples(folder: Bundle.main.bundleURL.appendingPathComponent("Contract")).api
        #expect(try await api.home().people.total > 0)
    }

    @Test func aVoiceMessageCanBeHeard() async throws {
        let api = Examples(folder: Bundle.main.bundleURL.appendingPathComponent("Contract")).api
        var query = MessagesQuery()
        query.words = "Sunday"
        let row = try #require(try await api.conversations(query).rows.first)
        let sound = try #require(try await api.conversation(row.id, ConversationPart()).messages.compactMap(\.playable).first)
        #expect(try AVAudioPlayer(data: try await api.voice(sound)).duration > 1.9)
    }

    @Test func bothLanguagesAreInside() throws {
        let path = try #require(Bundle.main.path(forResource: "pt", ofType: "lproj"))
        let portuguese = try #require(Bundle(path: path))
        #expect(portuguese.localizedString(forKey: "Home", value: nil, table: nil) == "Início")
        #expect(String(format: portuguese.localizedString(forKey: "%lld people", value: nil, table: nil), locale: Locale(identifier: "pt"), 1) == "1 pessoa")
    }

    @Test func theLinkOfTheCodeOpensTheApp() throws {
        let types = try #require(Bundle.main.object(forInfoDictionaryKey: "CFBundleURLTypes") as? [[String: Any]])
        #expect(types.contains { ($0["CFBundleURLSchemes"] as? [String])?.contains(PairingLink.scheme) == true })
    }
}

@Suite("The Keychain", .serialized)
struct KeychainTests {
    @Test func keepsOnePairingAndForgetsIt() throws {
        let vault = KeychainVault(service: "org.saudade.ios.tests")
        try vault.erase()
        #expect(try vault.load() == nil)
        let fingerprint = try #require(Fingerprint("47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU"))
        for token in ["one", "two"] {
            let pairing = Pairing(token: token, fingerprint: fingerprint, addresses: [Address("10.0.0.2:8768")!])
            try vault.save(pairing)
            #expect(try vault.load() == pairing)
        }
        try vault.erase()
        #expect(try vault.load() == nil)
    }
}

/// The rules iOS puts on the connections of an app (App Transport Security) hold only inside one, so
/// the real connection is tried here too, by every address the workflow names.
@Suite("The connection from inside the app", .enabled(if: ServerFile.found != nil), .timeLimit(.minutes(2)))
struct ConnectionInsideTests {
    @Test func pairsAtEveryKindOfAddress() async throws {
        let server = try #require(ServerFile.found)
        let hosts = (ProcessInfo.processInfo.environment["SAUDADE_HOSTS"] ?? "127.0.0.1").split(separator: ",")
        for host in hosts { await pair(String(host), server) }
    }

    /// A full name with a certificate nobody signed: iOS may refuse it whatever the app says. It is
    /// told and does not fail, because the computer can give its numeric address instead.
    @Test func pairsAtAFullName() async throws {
        let server = try #require(ServerFile.found)
        guard let host = ProcessInfo.processInfo.environment["SAUDADE_FULL_NAME"] else { return }
        await withKnownIssue("full names may be refused", isIntermittent: true) { await pair(host, server) }
    }

    private func pair(_ host: String, _ server: ServerFile) async {
        let start = ContinuousClock.now
        defer { print("CONNECT \(host): \(ContinuousClock.now - start), ended at \(Date())") }
        do {
            let link = try PairingLink("saudade://pair?v=1&a=\(host):\(server.port)&f=\(server.fingerprint)&c=good")
            let transport = PinnedTransport(fingerprint: link.fingerprint)
            defer { transport.close() }
            let found = try await Connection.pair(link, transport: transport, name: "Phone", model: "", language: "en", patience: .seconds(5))
            #expect(found.hello.name == "Test computer")
        } catch {
            Issue.record("\(host): \(error)")
        }
    }
}

struct ServerFile: Decodable {
    let port: Int
    let fingerprint: String

    static let found: ServerFile? = ProcessInfo.processInfo.environment["SAUDADE_TLS"]
        .flatMap { try? Data(contentsOf: URL(fileURLWithPath: $0)) }
        .flatMap { try? JSONDecoder().decode(ServerFile.self, from: $0) }
}
