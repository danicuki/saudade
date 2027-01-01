import SaudadeCore
import SwiftUI

/// Puts views side by side and goes on to the next line when there is no room.
struct Flow: Layout {
    var spacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        place(subviews, width: proposal.width ?? .infinity).size
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let spots = place(subviews, width: bounds.width).spots
        for (view, spot) in zip(subviews, spots) {
            view.place(at: CGPoint(x: bounds.minX + spot.minX, y: bounds.minY + spot.minY), proposal: ProposedViewSize(spot.size))
        }
    }

    private func place(_ subviews: Subviews, width: CGFloat) -> (size: CGSize, spots: [CGRect]) {
        var spots: [CGRect] = []
        var (x, y, line, widest) = (CGFloat.zero, CGFloat.zero, CGFloat.zero, CGFloat.zero)
        for view in subviews {
            var size = view.sizeThatFits(.unspecified)
            if size.width > width { size = view.sizeThatFits(ProposedViewSize(width: width, height: nil)) }
            if x > 0, x + size.width > width {
                x = 0
                y += line + spacing
                line = 0
            }
            spots.append(CGRect(origin: CGPoint(x: x, y: y), size: size))
            x += size.width + spacing
            line = max(line, size.height)
            widest = max(widest, x - spacing)
        }
        return (CGSize(width: widest, height: y + line), spots)
    }
}

/// A remark under the words of a row. A label would keep its text far from a small symbol in a list.
struct SmallNote: View {
    let text: LocalizedStringKey
    let symbol: String

    init(_ text: LocalizedStringKey, systemImage symbol: String) { (self.text, self.symbol) = (text, symbol) }

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 4) {
            Image(systemName: symbol).imageScale(.small).accessibilityHidden(true)
            Text(text)
        }
        .font(.footnote)
    }
}

struct Chip: View {
    let text: String
    var symbol: String?
    var color: Color = .secondary

    var body: some View {
        HStack(spacing: 4) {
            if let symbol { Image(systemName: symbol).imageScale(.small).accessibilityHidden(true) }
            Text(verbatim: text)
        }
        .font(.footnote.weight(.medium))
        .padding(.horizontal, 10)
        .padding(.vertical, 5)
        .background(color.opacity(0.13), in: .capsule)
        .foregroundStyle(color)
    }
}

/// Opens a conversation in its own app. Only on a tap, never by itself.
struct ReachButton<Face: View>: View {
    let reach: Reach
    let name: String
    @ViewBuilder let face: Face

    @Environment(\.openURL) private var openURL
    @Environment(Notices.self) private var notices

    var body: some View {
        if let url = reach.url {
            Button {
                openURL(url) { opened in
                    if !opened { notices.say(String(localized: "No app on this iPhone opens this address.")) }
                }
            } label: {
                face
            }
            .accessibilityLabel(
                reach.channel == "phone"
                    ? Text("Call \(name)")
                    : Text("Write to \(name) on \(Words.channel(reach.channel))"))
        }
    }
}
