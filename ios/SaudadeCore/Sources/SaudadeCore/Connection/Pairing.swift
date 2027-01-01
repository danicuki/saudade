import Foundation

/// What the phone keeps about the computer, and all it keeps: the token, the certificate's
/// fingerprint and the addresses. No name, no message and no answer is ever stored.
public struct Pairing: Codable, Equatable, Sendable {
    public var token: String
    public var fingerprint: Fingerprint
    public var addresses: [Address]
    /// The address that answered last: tried first.
    public var lastGood: Address?

    public init(token: String, fingerprint: Fingerprint, addresses: [Address], lastGood: Address? = nil) {
        self.token = token
        self.fingerprint = fingerprint
        self.addresses = addresses
        self.lastGood = lastGood
    }

    /// Every address to try, the last good one first.
    var order: [Address] {
        guard let lastGood else { return addresses }
        return [lastGood] + addresses.filter { $0 != lastGood }
    }
}

/// The phone is still locked, so nothing can be read yet. It says nothing about being paired.
public struct VaultLocked: Error, Equatable {
    public init() {}
}

/// Where the pairing is kept.
public protocol PairingVault: Sendable {
    /// nil when this phone is not paired. Throws `VaultLocked` when it is too early to know.
    func load() throws -> Pairing?
    func save(_ pairing: Pairing) throws
    func erase() throws
}

/// Keeps the pairing in memory only: the examples and the tests.
public final class MemoryVault: PairingVault, @unchecked Sendable {
    private let lock = NSLock()
    private var pairing: Pairing?

    public init(_ pairing: Pairing? = nil) { self.pairing = pairing }
    public func load() -> Pairing? { lock.withLock { pairing } }
    public func save(_ pairing: Pairing) { lock.withLock { self.pairing = pairing } }
    public func erase() { lock.withLock { pairing = nil } }
}

#if canImport(Security)
import Security

/// Keeps the pairing in the Keychain: this device only, readable only while it is unlocked, never
/// in a backup nor in iCloud.
public struct KeychainVault: PairingVault {
    public struct Refused: Error, Equatable { public let status: OSStatus }

    let service: String

    public init(service: String = "org.saudade.ios.pairing") { self.service = service }

    private var query: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service,
         kSecAttrAccount as String: "computer",
         kSecAttrSynchronizable as String: false]
    }

    public func load() throws -> Pairing? {
        var ask = query
        ask[kSecReturnData as String] = true
        ask[kSecMatchLimit as String] = kSecMatchLimitOne
        var found: CFTypeRef?
        let status = SecItemCopyMatching(ask as CFDictionary, &found)
        if status == errSecItemNotFound { return nil }
        if status == errSecInteractionNotAllowed { throw VaultLocked() }
        guard status == errSecSuccess, let data = found as? Data else { throw Refused(status: status) }
        // An entry this version cannot read is as good as none: the person pairs again.
        return try? JSONDecoder().decode(Pairing.self, from: data)
    }

    public func save(_ pairing: Pairing) throws {
        let fresh: [String: Any] = [
            kSecValueData as String: try JSONEncoder().encode(pairing),
            kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
        ]
        var status = SecItemUpdate(query as CFDictionary, fresh as CFDictionary)
        if status == errSecItemNotFound {
            status = SecItemAdd(query.merging(fresh) { $1 } as CFDictionary, nil)
        }
        guard status == errSecSuccess else { throw Refused(status: status) }
    }

    public func erase() throws {
        let status = SecItemDelete(query as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else { throw Refused(status: status) }
    }
}
#endif
