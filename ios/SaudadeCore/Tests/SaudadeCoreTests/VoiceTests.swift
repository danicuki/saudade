import Foundation
import Testing
@testable import SaudadeCore
#if canImport(AVFAudio)
import AVFAudio
#endif

@Suite("Voice messages") struct VoiceTests {
    /// Two seconds of four soft notes, as WhatsApp would send them.
    static let tone = URL(fileURLWithPath: #filePath).deletingLastPathComponent().appendingPathComponent("Files/tone.ogg")

    @Test func anOggBecomesACafWithTheSameSound() throws {
        let ogg = try Data(contentsOf: Self.tone)
        let caf = try #require(VoiceFile.caf(fromOgg: ogg))
        if let folder = ProcessInfo.processInfo.environment["SAVE_CAF"] { try caf.write(to: URL(fileURLWithPath: folder + "/tone.caf")) }
        #expect(caf.prefix(8) == Data("caff".utf8) + [0, 1, 0, 0])
        #expect(caf.count < ogg.count + 400)
        #if canImport(AVFAudio)
        let file = FileManager.default.temporaryDirectory.appendingPathComponent("\(UUID()).caf")
        defer { try? FileManager.default.removeItem(at: file) }
        try caf.write(to: file)
        let sound = try AVAudioFile(forReading: file)
        #expect(abs(Double(sound.length) / sound.fileFormat.sampleRate - 2) < 0.1)
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: sound.processingFormat, frameCapacity: AVAudioFrameCount(sound.length)))
        try sound.read(into: buffer)
        let samples = UnsafeBufferPointer(start: try #require(buffer.floatChannelData)[0], count: Int(buffer.frameLength))
        #expect(samples.contains { abs($0) > 0.1 }, "it is silence")
        #expect(try AVAudioPlayer(data: caf).duration > 1.9)
        #endif
    }

    @Test func anythingElseIsLeftAsItIs() throws {
        let ogg = try Data(contentsOf: Self.tone)
        #expect(VoiceFile.caf(fromOgg: Data()) == nil)
        #expect(VoiceFile.caf(fromOgg: Data("RIFF, and the rest".utf8)) == nil)
        #expect(VoiceFile.caf(fromOgg: ogg.prefix(30)) == nil)
        #expect(VoiceFile.caf(fromOgg: Data(ogg.map { $0 == UInt8(ascii: "H") ? 0 : $0 })) == nil)
        // Cut in the middle or damaged: what is there, or nothing, but never a crash.
        for length in stride(from: 0, to: ogg.count, by: 7) { _ = VoiceFile.caf(fromOgg: ogg.prefix(length)) }
        for place in stride(from: 0, to: ogg.count, by: 11) {
            var bad = ogg
            bad[place] = ~bad[place]
            _ = VoiceFile.caf(fromOgg: bad)
        }
    }
}
