import Foundation
import Testing
@testable import SaudadeCore

/// `ios/Contract/`, where both sides of the connection meet.
enum Files {
    static let contract = URL(fileURLWithPath: #filePath)   // ios/SaudadeCore/Tests/SaudadeCoreTests/ContractTests.swift
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        .appendingPathComponent("Contract")
}

@Test("The list of fields the app reads is up to date")
func readsAreWrittenDown() throws {
    let file = Files.contract.appendingPathComponent("reads.json")
    if ProcessInfo.processInfo.environment["SAVE_READS"] != nil {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        var text = String(decoding: try encoder.encode(Contract.reads), as: UTF8.self)
        text = text.replacingOccurrences(of: "\" : ", with: "\": ") + "\n"
        try text.write(to: file, atomically: true, encoding: .utf8)
    }
    let kept = try JSONDecoder().decode([String: [String: String]].self, from: Data(contentsOf: file))
    #expect(kept == Contract.reads, "run `SAVE_READS=1 swift test`, then `python tools/ios_fixtures.py`")
}
