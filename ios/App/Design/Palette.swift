import SaudadeCore
import SwiftUI
import UIKit

extension Color {
    /// A colour with a value for each appearance.
    init(light: UInt32, dark: UInt32) {
        self.init(uiColor: UIColor { traits in
            let value = traits.userInterfaceStyle == .dark ? dark : light
            return UIColor(red: CGFloat(value >> 16 & 0xff) / 255, green: CGFloat(value >> 8 & 0xff) / 255,
                           blue: CGFloat(value & 0xff) / 255, alpha: 1)
        })
    }

    /// Terracotta, for what can be tapped.
    static let ember = Color(light: 0xa64023, dark: 0xe27c58)
    /// The same under white letters: dark enough for them in both appearances.
    static let emberFill = Color(light: 0xa64023, dark: 0xb5502f)
    /// What others wrote, on the paper.
    static let bubble = Color(light: 0xffffff, dark: 0x2b2725)
    /// The paper everything lies on.
    static let paper = Color(light: 0xf5f0e8, dark: 0x171514)
}

extension String {
    /// The text with the words looked for marked, as a pen would.
    func marked(_ words: String) -> AttributedString {
        var out = AttributedString(self)
        for place in places(of: words) {
            guard let start = AttributedString.Index(place.lowerBound, within: out), let end = AttributedString.Index(place.upperBound, within: out) else { continue }
            // By their full names: UIKit has attributes called the same.
            out[start..<end][AttributeScopes.SwiftUIAttributes.BackgroundColorAttribute.self] = Color.yellow
            out[start..<end][AttributeScopes.SwiftUIAttributes.ForegroundColorAttribute.self] = Color.black
        }
        return out
    }
}

extension Band {
    /// The temperature of the relationship (docs/DESIGN.md): warm today, cool in the past.
    var color: Color {
        switch self {
        case .close: Color(light: 0xc44725, dark: 0xe87652)
        case .present: Color(light: 0xad6808, dark: 0xe5a63e)
        case .past: Color(light: 0x35727c, dark: 0x5daab5)
        case .distant: Color(light: 0x5c6c87, dark: 0x8797b3)
        case .none: Color(light: 0x968d83, dark: 0x6e6760)
        }
    }
}

extension EnvironmentValues {
    private struct BandsKey: EnvironmentKey { static let defaultValue = Bands.usual }

    /// From how much closeness each step starts, as the owner set it on the computer.
    var bands: Bands {
        get { self[BandsKey.self] }
        set { self[BandsKey.self] = newValue }
    }
}

extension RoleCode {
    /// The colours of the roles on the web page, where only the map uses them without their name.
    var color: Color {
        switch self {
        case .family: Color(light: 0xd95f8c, dark: 0xdf6593)
        case .friend: Color(light: 0xdf6430, dark: 0xe46a38)
        case .partner: Color(light: 0xd64242, dark: 0xea6c6c)
        case .business: Color(light: 0x3b6fd4, dark: 0x6b96f2)
        case .team: Color(light: 0x2474c7, dark: 0x4992eb)
        case .colleague: Color(light: 0x128b9e, dark: 0x35bad0)
        case .academic: Color(light: 0x199e6e, dark: 0x2cb585)
        case .deals: Color(light: 0x8a5e36, dark: 0xbb8f64)
        case .service: Color(light: 0xc98600, dark: 0xdb9614)
        case .acquaintance: Color(light: 0x9c958c, dark: 0x807a72)
        }
    }

    static func color(_ role: RoleCode?) -> Color { role?.color ?? Color(light: 0xcbc3b7, dark: 0x5a544e) }
}

extension View {
    /// Names of people and stories are set in a serif, as in the rest of Saudade.
    func bookish() -> some View { fontDesign(.serif) }

    /// Lists and forms lie on the paper of Saudade instead of the system's grey.
    func onPaper() -> some View { scrollContentBackground(.hidden).background(Color.paper) }

    /// The one thing to do on a screen.
    func prominent() -> some View { buttonStyle(.borderedProminent).tint(.emberFill) }
}
