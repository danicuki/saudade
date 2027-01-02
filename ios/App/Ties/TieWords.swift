import SaudadeCore
import SwiftUI

extension Words {
    static func strength(_ tie: Tie) -> String {
        switch tie.strength {
        case .veryStrong: String(localized: "very strong tie")
        case .strong: String(localized: "strong tie")
        case .medium: String(localized: "medium tie")
        case .weak: String(localized: "weak tie")
        case nil: String(localized: "tie")
        }
    }

    /// What two people share: "colleague · 3 groups in common · 2 email threads in common".
    static func shared(_ tie: Tie) -> String {
        var parts: [String] = []
        if tie.relation == "mesmo_grupo" {
            parts.append(String(localized: "in the same group"))
        } else if let label = tie.relationLabel {
            parts.append(label)
        }
        if tie.places > 0 { parts.append(String(localized: "\(tie.places) groups in common")) }
        if tie.threads > 0 { parts.append(String(localized: "\(tie.threads) email threads in common")) }
        return parts.isEmpty ? String(localized: "both are in your family") : parts.joined(separator: " · ")
    }
}
