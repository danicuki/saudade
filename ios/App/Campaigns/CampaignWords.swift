import SaudadeCore
import SwiftUI

extension Words {
    static func campaign(_ code: String) -> String {
        switch CampaignKind(rawValue: code) {
        case .article: String(localized: "Article")
        case .video: String(localized: "Video")
        case .book: String(localized: "Book")
        case .event: String(localized: "Event")
        case .newsletter: String(localized: "Newsletter invitation")
        case .reconnect: String(localized: "Reconnect")
        case nil: code
        }
    }

    static func sending(_ status: SendStatus) -> String {
        switch status {
        case .suggested: String(localized: "suggested")
        case .approved: String(localized: "put in by you")
        case .sent: String(localized: "sent")
        case .answered: String(localized: "answered")
        case .accepted: String(localized: "wants the newsletter")
        case .skipped: String(localized: "skipped")
        }
    }

    /// Why a tier is there. It is wider than the circles of the map.
    static func tierHint(_ code: String) -> String? {
        switch code {
        case "proximos": String(localized: "In touch with you today, family, or marked by you as close. Write the way you always do.")
        case "reconectar": String(localized: "Close to you once and far today, with this subject in common.")
        case "relevantes": String(localized: "Not close, but the subject suits them very well.")
        default: nil
        }
    }

    /// The app a message goes by.
    static func sender(_ channel: String?) -> String {
        switch channel {
        case nil: String(localized: "No address")
        case "sms": "SMS/iMessage"
        case let code?: self.channel(code)
        }
    }

    static func part(_ part: CampaignStore.Part) -> String {
        switch part {
        case .waiting: String(localized: "To decide")
        case .sent: String(localized: "Sent")
        case .skipped: String(localized: "Skipped")
        case .all: String(localized: "All")
        }
    }

    static func day(_ seconds: Double) -> String { Date(timeIntervalSince1970: seconds).formatted(date: .abbreviated, time: .omitted) }
}

extension SendStatus {
    var symbol: String {
        switch self {
        case .suggested, .approved: "circle.dashed"
        case .sent: "paperplane.fill"
        case .answered: "arrowshape.turn.up.left.fill"
        case .accepted: "heart.fill"
        case .skipped: "minus.circle"
        }
    }

    var color: Color {
        switch self {
        case .suggested, .skipped: .secondary
        case .approved: .accentColor
        case .sent, .answered, .accepted: .green
        }
    }
}

/// What went out today, against what is wise. Many equal emails in one day look like a mass mailing.
struct PaceNote: View {
    let pace: SendPace

    var body: some View {
        if pace.today >= pace.hint {
            Label("\(pace.today) emails sent today. Better to go on tomorrow.", systemImage: "gauge.with.needle.fill").foregroundStyle(.orange)
        } else if pace.today > 0 {
            Label("\(pace.today) emails sent today", systemImage: "gauge.with.needle")
        }
    }
}
