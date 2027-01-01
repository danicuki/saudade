import Foundation
import Testing
@testable import SaudadeCore

let print43 = "47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU"   // SHA-256 of nothing, base64url

@Suite("Pairing link")
struct PairingLinkTests {
    @Test func theLinkOfTheContract() throws {
        let link = try PairingLink("saudade://pair?v=1&a=192.168.1.20:8768,100.64.0.5:8768&f=\(print43)&c=AbC-123")
        #expect(link.addresses.map(\.description) == ["192.168.1.20:8768", "100.64.0.5:8768"])
        #expect(link.fingerprint.text == print43)
        #expect(link.code == "AbC-123")
    }

    @Test func spacesEscapesAndUnknownFieldsAreFine() throws {
        let link = try PairingLink("  SAUDADE://pair?c=a%2Fb&x=9&v=1&a=10.0.0.2%3A8768&f=\(print43)\n")
        #expect(link.code == "a/b")
        #expect(link.addresses.count == 1)
    }

    @Test(arguments: [
        ("https://saudade.example/pair?v=1", PairingLink.Problem.notSaudade), ("hello", .notSaudade), ("", .notSaudade),
        ("saudade://other?v=1", .notSaudade), ("saudade://pair", .damaged), ("saudade://pair?v=x", .damaged),
        ("saudade://pair?v=2&a=10.0.0.2:8768&f=\(print43)&c=1", .newer),
        ("saudade://pair?v=1&a=10.0.0.2:8768&f=short&c=1", .damaged),
        ("saudade://pair?v=1&a=10.0.0.2:8768&f=\(print43)&c=", .damaged),
        ("saudade://pair?v=1&a=&f=\(print43)&c=1", .damaged),
        ("saudade://pair?v=1&a=8.8.8.8:8768,evil.example:8768&f=\(print43)&c=1", .notPrivate),
    ])
    func whatIsWrongIsSaid(_ text: String, _ problem: PairingLink.Problem) {
        #expect(throws: problem) { try PairingLink(text) }
    }

    @Test func publicAddressesAreLeftOut() throws {
        let link = try PairingLink("saudade://pair?v=1&a=8.8.8.8:8768,10.0.0.2:8768,10.0.0.2:8768&f=\(print43)&c=1")
        #expect(link.addresses.map(\.description) == ["10.0.0.2:8768"])
    }
}

@Suite("Addresses")
struct AddressTests {
    @Test(arguments: ["10.0.0.1:1", "172.16.0.1:8768", "172.31.255.1:8768", "192.168.0.9:65535", "169.254.1.1:80", "100.64.0.1:8768",
                      "100.127.9.9:8768", "127.0.0.1:8768", "[fd7a:115c:a1e0::5]:8768", "[fe80::1]:8768", "[::1]:8768",
                      "my-computer.local:8768", "computer:8768", "desk.tail1234.ts.net:8768"])
    func privateOnes(_ text: String) { #expect(Address(text)?.description == text) }

    @Test(arguments: ["8.8.8.8:8768", "172.32.0.1:8768", "100.128.0.1:8768", "192.169.0.1:8768", "[2001:db8::1]:8768", "fd7a::1:8768",
                      "example.com:8768", "10.0.0.1", "10.0.0.1:0", "10.0.0.1:65536", "10.0.0.1:+80", "10.0.0:8768", "10.0.0.256:8768",
                      "user@10.0.0.1:8768", "10.0.0.1/x:8768", ":8768", "[]:8768", "", "a..local:1", "-a.local:1"])
    func theRestAreRefused(_ text: String) { #expect(Address(text) == nil) }
}

@Suite("Fingerprint")
struct FingerprintTests {
    @Test func onlyThirtyTwoBytes() {
        #expect(Fingerprint(print43) != nil)
        #expect(Fingerprint(print43 + "=") == nil)
        #expect(Fingerprint(String(print43.dropLast())) == nil)
        #expect(Fingerprint(print43.replacingOccurrences(of: "-", with: "+")) == nil)
        #expect(Fingerprint(String(repeating: "é", count: 43)) == nil)
    }

    #if canImport(CryptoKit)
    @Test func ofACertificate() {
        #expect(Fingerprint(certificate: Data()).text == print43)
        #expect(Fingerprint(print43)?.matches(certificate: Data()) == true)
        #expect(Fingerprint(print43)?.matches(certificate: Data([1])) == false)
    }
    #endif

    @Test func thePairingIsReadBackAsItWas() throws {
        let kept = Pairing(token: "t", fingerprint: Fingerprint(print43)!, addresses: [Address("10.0.0.2:8768")!, Address("[fd7a::5]:8768")!],
                           lastGood: Address("[fd7a::5]:8768")!)
        #expect(try JSONDecoder().decode(Pairing.self, from: JSONEncoder().encode(kept)) == kept)
        #expect(kept.order.map(\.description) == ["[fd7a::5]:8768", "10.0.0.2:8768"])
    }
}
