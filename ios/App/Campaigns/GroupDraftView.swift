import SaudadeCore
import SwiftUI

/// One message for a whole group. No app opens a group from outside: the words are copied and pasted there.
struct GroupDraftView: View {
    private let store: CampaignStore
    private let key: String
    @State private var message: MessageText
    @State private var isBusy = false
    @State private var isAway = false
    @State private var asksIfSent = false
    @FocusState private var isWriting: Bool
    @Environment(Notices.self) private var notices
    @Environment(Session.self) private var session
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var phase

    init(store: CampaignStore, key: String) {
        (self.store, self.key) = (store, key)
        _message = State(initialValue: MessageText(text: store.group(key)?.draft) { words in try await store.changeGroup(key, .draft(words.text)) })
    }

    var body: some View {
        Group {
            if let group = store.group(key) {
                form(group)
            } else {
                ContentUnavailableView("Not in this campaign any more", systemImage: "person.3").background(Color.paper)
            }
        }
        .navigationTitle("Message for a group")
        .navigationBarTitleDisplayMode(.inline)
        .accessibilityIdentifier("group-draft")
    }

    private func form(_ group: GroupDraft) -> some View {
        Form {
            Section {
                VStack(alignment: .leading, spacing: 4) {
                    Text(verbatim: group.title.isEmpty ? String(localized: "Group without a name") : group.title).font(.headline).bookish()
                    SmallNote("\(group.app)", systemImage: Words.channelSymbol(group.source)).foregroundStyle(.secondary)
                    if !group.status.isWaiting { SmallNote("\(Words.sending(group.status))", systemImage: group.status.symbol).foregroundStyle(group.status.color) }
                }
                LabeledContent("People in it") { Text(group.members, format: .number) }
                LabeledContent("It suits") { Text(group.relevant, format: .number) }
                ForEach(Array(group.reasons.enumerated()), id: \.offset) { _, reason in Text(verbatim: session.text(reason).capitalizedFirst).font(.subheadline) }
                if let note = group.note, group.status == .skipped { LabeledContent("Reason") { Text(verbatim: session.text(note)) } }
                if let excluded = group.excluded {
                    Label { Text(verbatim: session.text(excluded).capitalizedFirst) } icon: { Image(systemName: "nosign").foregroundStyle(.red) }
                }
            }
            if store.work.isRunning { WorkSection(work: store.work) }
            if group.excluded == nil { words(group) }
            decisions(group)
        }
        .onPaper()
        .disabled(isBusy)
        .scrollDismissesKeyboard(.interactively)
        .toolbar {
            ToolbarItemGroup(placement: .keyboard) {
                Spacer()
                Button("Done") { isWriting = false }
            }
        }
        .task(id: message.words) {
            try? await Task.sleep(for: .seconds(1.5))
            if !Task.isCancelled { save() }
        }
        .onDisappear(perform: save)
        .onChange(of: group.draft) { message.take(text: group.draft, subject: nil) }
        .onChange(of: phase) {
            if phase == .background { save() }
            if phase == .active, isAway { (isAway, asksIfSent) = (false, true) }
        }
        .alert("Did you send it?", isPresented: $asksIfSent) {
            Button("Yes, sent") { settle(.sent) }
            Button("Not yet", role: .cancel) {}
        } message: {
            Text("To the group \(group.title).")
        }
    }

    private func words(_ group: GroupDraft) -> some View {
        Section {
            TextField("Write your message", text: $message.text, axis: .vertical).lineLimit(5...).focused($isWriting).accessibilityIdentifier("draft")
            if message.text.isEmpty, group.status == .suggested {
                Button("Let the model write it", systemImage: "sparkles") { run { try await store.write(.group(key)) } }.disabled(store.work.isRunning)
            }
            Button("Copy the message", systemImage: "doc.on.doc") {
                Clipboard.copy(message.text)
                isAway = group.status == .suggested
                notices.say(String(localized: "Copied. Open the group in \(group.app) and paste it."))
            }
            .disabled(message.text.isEmpty)
        } header: {
            Text("Message")
        } footer: {
            Text("Short, and without anybody's name.")
        }
    }

    private func decisions(_ group: GroupDraft) -> some View {
        Section {
            if group.status == .suggested {
                if group.excluded == nil { Button("I already sent it", systemImage: "checkmark") { settle(.sent) } }
                Button("Skip", systemImage: "forward") { settle(.skipped) }
            } else {
                Button("Undo", systemImage: "arrow.uturn.backward") { settle(.suggested) }
            }
        } footer: {
            if group.status == .suggested { Text("A message sent here counts for each person in the group, and their own messages are skipped.") }
        }
    }

    private func settle(_ status: SendStatus) {
        run {
            try await message.save()
            let change = try await store.changeGroup(key, .status(status))
            switch status {
            case .sent: notices.say(change.covered > 0 ? String(localized: "Sent. \(change.covered) messages of its people skipped") : String(localized: "Marked as sent"))
            case .skipped: notices.say(String(localized: "Group skipped"))
            default: notices.say(change.restored > 0 ? String(localized: "Undone. \(change.restored) messages of its people are back") : String(localized: "Undone"))
            }
            if status != .suggested { dismiss() }
        }
    }

    private func save() {
        guard message.isChanged else { return }
        Task { do { try await message.save() } catch { notices.complain(error) } }
    }

    private func run(_ work: @escaping @MainActor () async throws -> Void) {
        isBusy = true
        Task {
            do { try await work() } catch { notices.complain(error) }
            isBusy = false
        }
    }
}
