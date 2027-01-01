import Observation
import SaudadeCore
import SwiftUI

/// Short messages at the foot of the screen: what was done, with a way back, or why it was not.
@MainActor @Observable
final class Notices {
    struct Notice: Identifiable, Equatable {
        let id = UUID()
        let text: String
        let isTrouble: Bool
        let undo: (@MainActor () async -> Void)?

        static func == (one: Notice, other: Notice) -> Bool { one.id == other.id }
    }

    private(set) var current: Notice?

    func say(_ text: String, undo: (@MainActor () async -> Void)? = nil) { show(Notice(text: text, isTrouble: false, undo: undo)) }

    func complain(_ error: any Error) {
        guard !error.isCancellation else { return }
        let trouble = Trouble(Failure(error))
        show(Notice(text: "\(trouble.title). \(trouble.detail)", isTrouble: true, undo: nil))
    }

    func dismiss(_ notice: Notice) {
        if current == notice { current = nil }
    }

    private func show(_ notice: Notice) {
        current = notice
        AccessibilityNotification.Announcement(notice.text).post()
    }

    /// Does something and says so, with a way back. Every action of a list goes through here.
    func act(_ done: String, _ work: @MainActor () async throws -> [JSONValue], undo: @escaping @MainActor ([JSONValue]) async throws -> Void) async {
        do {
            let items = try await work()
            let back: @MainActor () async -> Void = { [weak self] in
                do {
                    try await undo(items)
                    self?.say(String(localized: "Undone"))
                } catch {
                    self?.complain(error)
                }
            }
            say(done, undo: items.isEmpty ? nil : back)
        } catch {
            complain(error)
        }
    }
}

struct NoticeView: View {
    @Environment(Notices.self) private var notices

    var body: some View {
        ZStack {
            if let notice = notices.current {
                card(notice)
                    .transition(.move(edge: .bottom).combined(with: .opacity))
                    .task(id: notice.id) {
                        try? await Task.sleep(for: .seconds(notice.undo == nil && !notice.isTrouble ? 3 : 8))
                        if !Task.isCancelled { notices.dismiss(notice) }
                    }
            }
        }
        .animation(.snappy, value: notices.current)
        .sensoryFeedback(trigger: notices.current) { _, new in
            new.map { $0.isTrouble ? .error : .success }
        }
    }

    private func card(_ notice: Notices.Notice) -> some View {
        HStack(spacing: 12) {
            if notice.isTrouble { Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange).accessibilityHidden(true) }
            Text(verbatim: notice.text).font(.subheadline).frame(maxWidth: .infinity, alignment: .leading)
            if let undo = notice.undo {
                Button("Undo") {
                    notices.dismiss(notice)
                    Task { await undo() }
                }
                .font(.subheadline.weight(.semibold))
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .background(.regularMaterial, in: .rect(cornerRadius: 16))
        .shadow(color: .black.opacity(0.15), radius: 12, y: 4)
        .padding(.horizontal, 12)
        .onTapGesture { notices.dismiss(notice) }
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("notice")
    }
}
