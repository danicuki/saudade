import SaudadeCore
import SwiftUI

/// Questions one at a time: what to look at, the answers at the thumb, and a way back.
struct QueueScreen<Item: Identifiable & Sendable, Content: View, Answers: View>: View where Item.ID: Sendable {
    let queue: Queue<Item>
    @ViewBuilder let content: (Item) -> Content
    @ViewBuilder let answers: (Item) -> Answers
    @Environment(Notices.self) private var notices

    var body: some View {
        screen
            .background(Color.paper)
            .toolbar {
                ToolbarItemGroup(placement: .topBarTrailing) {
                    Button("Undo", systemImage: "arrow.uturn.backward") {
                        Task { do { try await queue.undo() } catch { notices.complain(error) } }
                    }
                    .disabled(!queue.canUndo)
                    .accessibilityIdentifier("undo")
                    Button("Skip") { withAnimation { queue.skip() } }
                        .disabled(queue.current == nil || queue.isSaving)
                        .accessibilityIdentifier("skip")
                }
            }
            .navigationBarTitleDisplayMode(.inline)
            .sensoryFeedback(.selection, trigger: queue.total)
            .task { if !queue.hasLoaded { await queue.load() } }
    }

    @ViewBuilder private var screen: some View {
        if let item = queue.current {
            List { content(item) }
                .onPaper()
                .id(item.id)   // the next question starts at its top
                .safeAreaInset(edge: .bottom) {
                    VStack(spacing: 8) {
                        answers(item).controlSize(.large).disabled(queue.isSaving)
                        Text("\(queue.total) waiting").font(.footnote).foregroundStyle(.secondary)
                    }
                    .padding(.horizontal)
                    .padding(.vertical, 8)
                    .frame(maxWidth: .infinity)
                    .background(.bar)
                }
        } else if !queue.hasLoaded {
            if let failure = queue.failure {
                TroubleView(failure: failure) { await queue.load() }
            } else {
                ProgressView().controlSize(.large).frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        } else if !queue.skipped.isEmpty {
            ContentUnavailableView {
                Label("You skipped \(queue.skipped.count)", systemImage: "arrow.uturn.forward")
            } description: {
                Text("There is nothing else to decide here.")
            } actions: {
                Button("Look at them again") { queue.lookAgain() }.prominent()
            }
        } else {
            ContentUnavailableView("Nothing is waiting", systemImage: "checkmark.circle",
                                   description: Text("New questions come when your computer finds them."))
        }
    }
}

extension Queue {
    /// Saves a decision on the question on top, and keeps the way back.
    func settle(_ api: API, _ notices: Notices, _ decide: @escaping @MainActor () async throws -> Decided) {
        Task {
            do {
                try await answer {
                    let before = try await decide().undo
                    let back: Undo = { try await api.undoDecisions(before) }
                    return before.isEmpty ? nil : back
                }
            } catch {
                notices.complain(error)
            }
        }
    }
}

/// A no and a yes at the thumb, one under the other when the letters are very large.
struct TwoAnswers: View {
    let no: LocalizedStringKey
    let yes: LocalizedStringKey
    let answer: @MainActor (Bool) -> Void
    @Environment(\.dynamicTypeSize) private var letters

    var body: some View {
        let layout = letters.isAccessibilitySize ? AnyLayout(VStackLayout(spacing: 8)) : AnyLayout(HStackLayout(spacing: 12))
        layout {
            Button { answer(false) } label: { Text(no).frame(maxWidth: .infinity) }
                .buttonStyle(.bordered)
                .accessibilityIdentifier("no")
            Button { answer(true) } label: { Text(yes).frame(maxWidth: .infinity) }
                .prominent()
                .accessibilityIdentifier("yes")
        }
    }
}

/// One of the people of a question: a tap opens the whole page.
struct SideRows: View {
    let side: Side
    /// Lines of addresses and accounts shown here.
    var limit = 4

    var body: some View {
        NavigationLink(value: Route.person(uid: side.uid, name: side.name)) {
            FaceRow {
                Avatar(uid: side.uid, name: side.name, band: .none, hasPhoto: side.hasPhoto)
            } content: {
                VStack(alignment: .leading, spacing: 3) {
                    Text(verbatim: Words.name(side.name)).font(.headline).bookish()
                    ForEach(lines, id: \.self) { Text(verbatim: $0).font(.subheadline).foregroundStyle(.secondary) }
                }
            }
        }
        AccountLines(accounts: side.identities, limit: limit)
    }

    private var lines: [String] {
        let work = side.work.first.map { [$0.title, $0.org].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ") } ?? ""
        return [work, side.cities.prefix(2).joined(separator: "; "), history].filter { !$0.isEmpty }
    }

    /// "2001–2026 · 411 emails · 1,426 messages · 2 groups".
    private var history: String {
        guard let years = Words.years(side.first, side.last) else { return String(localized: "no conversation here") }
        var parts = [years]
        if side.emails > 0 { parts.append(String(localized: "\(side.emails) emails")) }
        if side.messages > 0 { parts.append(String(localized: "\(side.messages) messages")) }
        if side.groups > 0 { parts.append(String(localized: "\(side.groups) groups in common")) }
        return parts.joined(separator: " · ")
    }
}

/// The addresses and accounts of somebody, in few lines.
struct AccountLines: View {
    let accounts: [Side.Account]
    let limit: Int

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(accounts.prefix(limit)) { account in
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Image(systemName: Words.channelSymbol(account.kindCode))
                        .imageScale(.small)
                        .foregroundStyle(.secondary)
                        .frame(width: 20)
                        .accessibilityLabel(Text(verbatim: Words.channel(account.kindCode)))
                    Text(verbatim: Words.account(account.kindCode, account.value, handle: account.handle)).lineLimit(2).textSelection(.enabled)
                }
                .accessibilityElement(children: .combine)
            }
            if accounts.count > limit { Text("and \(accounts.count - limit) more").foregroundStyle(.secondary) }
        }
        .font(.subheadline)
    }
}

/// Why two people may be one, in the computer's words.
struct FactRows: View {
    let facts: [ServerText]
    @Environment(Session.self) private var session

    var body: some View {
        ForEach(Array(facts.enumerated()), id: \.offset) { _, fact in Text(verbatim: session.text(fact)).font(.subheadline) }
    }
}

extension Words {
    /// "2001–2026", or one year.
    static func years(_ first: String?, _ last: String?) -> String? {
        guard let first = first?.prefix(4), !first.isEmpty else { return nil }
        guard let last = last?.prefix(4), !last.isEmpty, last != first else { return String(first) }
        return "\(first)–\(last)"
    }

    /// An address as a person reads it: the inner numbers of some networks say nothing.
    static func account(_ kind: String, _ value: String, handle: String?) -> String {
        if let handle, !handle.isEmpty { return kind == "twitter" && !handle.hasPrefix("@") ? "@\(handle)" : handle }
        let isNumber = !value.isEmpty && value.allSatisfy(\.isNumber)
        switch kind {
        case "signal" where !value.hasPrefix("+"), "telegram" where isNumber, "twitter" where isNumber, "whatsapp" where value.hasPrefix("lid:"):
            return String(localized: "\(channel(kind)) account")
        case "instagram" where value.hasPrefix("name:"):
            return String(value.dropFirst(5))
        default:
            return value
        }
    }

    static func chance(_ chance: Double) -> String { chance.formatted(.percent.precision(.fractionLength(0))) }
}
