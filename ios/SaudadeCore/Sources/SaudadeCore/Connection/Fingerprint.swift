import Foundation
#if canImport(CryptoKit)
import CryptoKit
#endif

/// The SHA-256 of the computer's certificate (DER), as the pairing code writes it: base64url
/// without padding, 43 characters. The phone trusts this certificate and no other.
public struct Fingerprint: Hashable, Sendable, Codable {
    public let text: String

    public init?(_ text: String) {
        guard text.count == 43, let bytes = Self.bytes(text), bytes.count == 32, Self.text(bytes) == text else { return nil }
        self.text = text
    }

    public init(from decoder: any Decoder) throws {
        let box = try decoder.singleValueContainer()
        guard let value = Fingerprint(try box.decode(String.self)) else {
            throw DecodingError.dataCorruptedError(in: box, debugDescription: "not a fingerprint")
        }
        self = value
    }

    public func encode(to encoder: any Encoder) throws {
        var box = encoder.singleValueContainer()
        try box.encode(text)
    }

    #if canImport(CryptoKit)
    public init(certificate der: Data) {
        text = Self.text(Data(SHA256.hash(data: der)))
    }

    public func matches(certificate der: Data) -> Bool { Fingerprint(certificate: der) == self }
    #endif

    private static func bytes(_ text: String) -> Data? {
        let plain = text.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        return Data(base64Encoded: plain + "=")
    }

    static func text(_ bytes: Data) -> String {
        bytes.base64EncodedString().replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
    }
}
