import Foundation

/// The voice messages of WhatsApp and Telegram are Opus sound in an Ogg file. An iPhone plays Opus,
/// but not every iOS opens an Ogg: here the same sound, untouched, goes into a CAF file, Apple's own
/// box for it. Nothing is decoded and nothing is written to the disk.
public enum VoiceFile {
    /// The sound of an Ogg Opus file in a CAF file; nil when the data is anything else.
    public static func caf(fromOgg data: Data) -> Data? {
        guard let (packets, end) = packets([UInt8](data)), packets.count > 2,
              let head = packets.first, head.count >= 19, head.starts(with: Array("OpusHead".utf8)),
              head[18] == 0 else { return nil }   // one stream, of one or two channels
        let channels = Int(head[9])
        let sounds = packets.dropFirst(2).filter { !$0.isEmpty }   // after the head comes a packet of names
        let lengths = sounds.map(frames)
        guard (1...2).contains(channels), let first = lengths.first, !lengths.contains(0) else { return nil }

        let total = lengths.reduce(0, +)
        let skipped = min(Int(head[10]) | Int(head[11]) << 8, total)
        // The last page says how much sound there is; the rest of the last packet is silence.
        let real = end > skipped && end <= total ? end - skipped : total - skipped
        let isEven = lengths.allSatisfy { $0 == first }

        var description = Bytes()
        description.add(Double(48_000).bitPattern)
        description.add("opus")
        for value in [0, 0, isEven ? first : 0, channels, 0] { description.add(UInt32(value)) }

        var layout = Bytes()
        layout.add(UInt32(channels == 1 ? 100 << 16 | 1 : 101 << 16 | 2))
        layout.add(UInt32(0))
        layout.add(UInt32(0))

        var table = Bytes()
        table.add(UInt64(sounds.count))
        table.add(UInt64(real))
        table.add(UInt32(skipped))
        table.add(UInt32(total - skipped - real))
        for (sound, length) in zip(sounds, lengths) {
            table.add(packed: sound.count)
            if !isEven { table.add(packed: length) }
        }

        var body = Bytes()
        body.add(UInt32(0))   // never edited
        for sound in sounds { body.all += sound }

        var file = Bytes()
        file.add("caff")
        file.add(UInt16(1))
        file.add(UInt16(0))
        for (name, chunk) in [("desc", description), ("chan", layout), ("pakt", table), ("data", body)] {
            file.add(name)
            file.add(UInt64(chunk.all.count))
            file.all += chunk.all
        }
        return Data(file.all)
    }

    /// Takes the packets out of the pages of an Ogg file, with the position the last page gives.
    private static func packets(_ bytes: [UInt8]) -> (packets: [[UInt8]], end: Int)? {
        var packets: [[UInt8]] = []
        var open: [UInt8] = []
        var (at, end) = (0, 0)
        while at + 27 <= bytes.count, bytes[at..<at + 4].elementsEqual("OggS".utf8) {
            let position = (0..<8).reversed().reduce(UInt64(0)) { $0 << 8 | UInt64(bytes[at + 6 + $1]) }
            if position < 1 << 40 { end = Int(position) }   // all ones: no packet ends in this page
            let sizes = at + 27
            var next = sizes + Int(bytes[at + 26])
            guard next <= bytes.count else { break }
            for size in bytes[sizes..<next] {
                guard next + Int(size) <= bytes.count else { return packets.isEmpty ? nil : (packets, end) }   // cut short
                open += bytes[next..<next + Int(size)]
                next += Int(size)
                if size < 255 {
                    packets.append(open)
                    open = []
                }
            }
            at = next
        }
        return packets.isEmpty ? nil : (packets, end)
    }

    /// How long a packet of Opus sounds, in samples of 48 kHz (RFC 6716, section 3.1). 0: not valid.
    private static func frames(_ packet: [UInt8]) -> Int {
        let kind = Int(packet[0] >> 3)
        let length = kind < 12 ? [480, 960, 1920, 2880][kind & 3] : kind < 16 ? [480, 960][kind & 1] : 120 << (kind & 3)
        let count = switch packet[0] & 3 {
        case 0: 1
        case 1, 2: 2
        default: packet.count > 1 ? Int(packet[1] & 63) : 0
        }
        return length * count
    }

    /// Numbers written the way CAF wants them: the big end first.
    private struct Bytes {
        var all: [UInt8] = []
        mutating func add(_ text: String) { all += Array(text.utf8) }
        mutating func add<T: FixedWidthInteger>(_ value: T) { withUnsafeBytes(of: value.bigEndian) { all += Array($0) } }
        /// Seven bits in each byte, the top one saying that more follow.
        mutating func add(packed value: Int) {
            var groups = [UInt8(value & 127)]
            var rest = value >> 7
            while rest > 0 {
                groups.append(UInt8(rest & 127) | 128)
                rest >>= 7
            }
            all += groups.reversed()
        }
    }
}
