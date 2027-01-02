import SaudadeCore
import SwiftUI

/// One person of a campaign after the other: why them, the words, and what became of the message.
struct RecipientView: View {
    let store: CampaignStore
    @State private var uid: String
    @Environment(\.dismiss) private var dismiss

    init(store: CampaignStore, uid: String) {
        self.store = store
        _uid = State(initialValue: uid)
    }

    var body: some View {
        Group {
            if let person = store.person(uid) {
                RecipientForm(store: store, person: person, next: goOn).id(uid)
            } else {
                ContentUnavailableView("Not in this campaign any more", systemImage: "person.crop.circle.badge.questionmark").background(Color.paper)
            }
        }
        .navigationTitle(store.count(.waiting) > 0 ? Text("\(store.count(.waiting)) to decide") : Text("Message"))
        .navigationBarTitleDisplayMode(.inline)
        .accessibilityIdentifier("recipient")
    }

    /// To the next one who waits; back to the list after the last.
    private func goOn() {
        if let next = store.next(after: uid) { withAnimation { uid = next.uid } } else { dismiss() }
    }
}

private struct RecipientForm: View {
    private enum Question: String, Identifiable { case reason, yes, address; var id: String { rawValue } }

    let store: CampaignStore
    let person: Recipient
    let next: @MainActor () -> Void

    @State private var message: MessageText
    @State private var isBusy = false
    /// The owner went to another app with the message: on the way back, whether it was sent is asked.
    @State private var isAway = false
    @State private var asksIfSent = false
    @State private var asksToSkip = false
    @State private var asksToShut = false
    /// What was asked for, held until they say that writing again so soon is fine.
    @State private var tooSoon: Step?
    @State private var question: Question?
    @State private var answer = ""
    @FocusState private var isWriting: Bool
    @Environment(Notices.self) private var notices
    @Environment(Session.self) private var session
    @Environment(\.openURL) private var openURL
    @Environment(\.scenePhase) private var phase

    private enum Step: Equatable { case open(URL), sent }

    init(store: CampaignStore, person: Recipient, next: @escaping @MainActor () -> Void) {
        (self.store, self.person, self.next) = (store, person, next)
        _message = State(initialValue: MessageText(text: person.draft, subject: person.subject) { [uid = person.uid, isEmail = person.channel == "email"] words in
            try await store.change(uid, .draft(words.text, subject: isEmail ? words.subject : nil))
        })
    }

    var body: some View { asking(saving(form)) }

    private var form: some View {
        Form {
            who
            if store.work.isRunning { WorkSection(work: store.work) }
            if !person.isShut { words }
            if !person.isShut { sending }
            decisions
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
    }

    /// What was typed is saved at each pause, and when the screen goes away.
    private func saving(_ content: some View) -> some View {
        content
            .task(id: message.words) {
                try? await Task.sleep(for: .seconds(1.5))
                if !Task.isCancelled { save() }
            }
            .onDisappear(perform: save)
            .onChange(of: person.draft) { message.take(text: person.draft, subject: person.subject) }
            .onChange(of: phase) {
                if phase == .background { save() }
                if phase == .active, isAway { (isAway, asksIfSent) = (false, true) }
            }
    }

    private func asking(_ content: some View) -> some View {
        skipping(writingAgain(content))
            .confirmationDialog("Never write to \(Words.name(person.name)) again?", isPresented: $asksToShut, titleVisibility: .visible) {
                Button("Do not contact", role: .destructive, action: shut)
            } message: {
                Text("No campaign will suggest them any more.")
            }
            .alert(title(of: question), isPresented: $question.isPresent, presenting: question) { question in
                answerField(question)
                Button("Save") { take(question) }
                Button("Cancel", role: .cancel) {}
            } message: { question in
                if question != .reason { Text("The address they want to use. Leave it empty if they did not say.") }
            }
    }

    @ViewBuilder private func answerField(_ question: Question) -> some View {
        if question == .reason {
            TextField("Reason", text: $answer)
        } else {
            TextField("Email", text: $answer).keyboardType(.emailAddress).textInputAutocapitalization(.never)
        }
    }

    private func writingAgain(_ content: some View) -> some View {
        content.alert("Did you send it?", isPresented: $asksIfSent) {
            Button("Yes, sent") { settle(.sent) }
            Button("Not yet", role: .cancel) {}
        } message: {
            Text("To \(Words.name(person.name)), by \(Words.sender(person.channel)).")
        }
        .confirmationDialog("Write again so soon?", isPresented: $tooSoon.isPresent, titleVisibility: .visible, presenting: tooSoon) { step in
            Button(step == .sent ? "It was sent" : "Write anyway") { go(step) }
        } message: { _ in
            if let recent = person.recent { Text("\(Words.name(person.name)) got “\(recent.campaign ?? "")” on \(Words.day(recent.time)). Another message so soon can tire.") }
        }
    }

    private func skipping(_ content: some View) -> some View {
        content.confirmationDialog("Why skip?", isPresented: $asksToSkip, titleVisibility: .visible) {
            ForEach(store.page.value?.skipReasons ?? [], id: \.self) { reason in
                Button { settle(.skipped, note: reason) } label: { Text(verbatim: reason.capitalizedFirst) }
            }
            Button("Another reason…") { ask(.reason, "") }
            Button("No reason") { settle(.skipped) }
        }
    }

    // MARK: Who and why

    private var who: some View {
        Section {
            NavigationLink(value: Route.person(uid: person.uid, name: person.name)) {
                FaceRow {
                    Avatar(uid: person.uid, name: person.name, band: .none, hasPhoto: person.hasPhoto)
                } content: {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(verbatim: Words.name(person.name)).font(.headline).bookish()
                        SmallNote("\(Words.sending(person.status))", systemImage: person.status.symbol).foregroundStyle(person.status.color)
                    }
                }
            }
            if !person.reasons.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Why them").font(.footnote).foregroundStyle(.secondary)
                    ForEach(Array(person.reasons.enumerated()), id: \.offset) { _, reason in Text(verbatim: session.text(reason).capitalizedFirst) }
                }
                .font(.subheadline)
                .accessibilityElement(children: .combine)
            }
            if let excluded = person.excluded {
                Label { Text("Do not contact: \(session.text(excluded))") } icon: { Image(systemName: "nosign").foregroundStyle(.red) }
            }
            if let note = person.note, person.status == .skipped { LabeledContent("Reason") { Text(verbatim: session.text(note)) } }
            if person.needsRest, let recent = person.recent {
                Label("Got “\(recent.campaign ?? "")” on \(Words.day(recent.time))", systemImage: "clock").font(.subheadline)
            }
            ForEach(person.groups, id: \.self) { group in
                Label(group.statusCode == SendStatus.sent.rawValue ? "Already got it in the group \(group.title)" : "Also in the group \(group.title)", systemImage: "person.3").font(.subheadline)
            }
            if person.isWeakJoin {
                VStack(alignment: .leading, spacing: 8) {
                    Text("This page joins entries only because their names match. Look at it before you write.").font(.subheadline)
                    Button("It is one person", systemImage: "checkmark") { run { try await store.api.confirmJoins(person.uid); await store.load() } }
                }
            }
        }
    }

    // MARK: The words

    private var words: some View {
        Section {
            if person.channel == "email" {
                TextField("Subject", text: $message.subject, prompt: Text(verbatim: person.subjectFallback.isEmpty ? String(localized: "Subject") : person.subjectFallback))
                    .focused($isWriting)
                    .accessibilityIdentifier("subject")
            }
            TextField("Write your message", text: $message.text, axis: .vertical)
                .lineLimit(5...)
                .focused($isWriting)
                .accessibilityIdentifier("draft")
            if message.text.isEmpty, !person.status.isDone {
                Button("Let the model write it", systemImage: "sparkles") { run { try await store.write(.person(person.uid)) } }.disabled(store.work.isRunning)
            }
            if let url = person.versionURL.flatMap(URL.init(string:)) {
                Button("Copy the link", systemImage: "link") { copy(url.absoluteString) }
            }
        } header: {
            HStack {
                Text("Message")
                Spacer()
                if message.isSaving { ProgressView().controlSize(.mini) }
            }
        } footer: {
            if person.isEdited { Text("In your own words: the model does not change them.") }
        }
    }

    // MARK: Sending it

    private var sending: some View {
        Section {
            if let way = person.way {
                Button(person.channel == "email" ? "Write the email" : "Open in \(Words.sender(person.channel))", systemImage: Words.channelSymbol(person.channel ?? "")) { start(.open(way)) }
                    .accessibilityIdentifier("open-message")
            }
            if let gmail = person.gmailWay { Button("Open in Gmail", systemImage: "arrow.up.right.square") { start(.open(gmail)) } }
            Button("Copy the message", systemImage: "doc.on.doc") { copy(message.text) }.disabled(message.text.isEmpty)
        } header: {
            if let address = person.address { Text(verbatim: address).textCase(nil) } else { Text("No address was found") }
        } footer: {
            VStack(alignment: .leading, spacing: 4) {
                if person.way == nil {
                    Text("Copy the message and paste it where you talk to them.")
                } else if !person.takesWords {
                    Text("This app does not take the words: they are copied, and you paste them there.")
                } else {
                    Text("You send it yourself, in the app that opens.")
                }
                if let status = person.emailStatus, status != "active", status != "valid" { Text("This address is \(Words.status(status)).") }
            }
        }
    }

    private func start(_ step: Step) {
        if person.needsRest { tooSoon = step } else { go(step) }
    }

    private func go(_ step: Step) {
        switch step {
        case .sent: settle(.sent)
        case .open(let first):
            isWriting = false
            run {
                guard try await store.isReal() else {
                    return notices.say(String(localized: "These people are not real, so nothing is sent to them."))
                }
                // Saved first, so that the address carries the words on the screen.
                try await message.save()
                let isGmail = first == person.gmailWay
                let fresh = store.person(person.uid)
                let url = (isGmail ? fresh?.gmailWay : fresh?.way) ?? first
                if !person.takesWords { Clipboard.copy(message.text) }
                openURL(url) { opened in
                    if opened { isAway = !person.status.isDone } else { notices.say(String(localized: "No app on this iPhone opens it.")) }
                }
            }
        }
    }

    // MARK: What became of it

    private var decisions: some View {
        Section {
            switch person.status {
            case .suggested, .approved:
                if !person.isShut { Button("I already sent it", systemImage: "checkmark") { start(.sent) }.accessibilityIdentifier("sent") }
                Button("Skip", systemImage: "forward") { asksToSkip = true }.accessibilityIdentifier("skip")
            case .sent:
                Button("They answered", systemImage: "arrowshape.turn.up.left") { mark(.status(.answered), String(localized: "Marked as answered")) }
            case .skipped:
                if !person.isShut { Button("Put back", systemImage: "arrow.uturn.backward") { mark(.status(.suggested), String(localized: "Back in the list")) } }
            case .answered, .accepted: EmptyView()
            }
            if person.canAccept(store.page.value?.campaign.kind ?? "") {
                Button("They want the newsletter", systemImage: "heart") { ask(.yes, person.emailHint ?? "") }
            }
            if person.accepted {
                Button { ask(.address, person.newsletterEmail ?? person.emailHint ?? "") } label: {
                    LabeledContent("Newsletter") { Text(verbatim: person.newsletterEmail ?? String(localized: "no address")) }
                }
                Button("They no longer want it", systemImage: "heart.slash") { mark(.noConsent, String(localized: "Out of the newsletter, in every campaign")) }
            }
            if !person.isShut { Button("Do not contact", systemImage: "nosign", role: .destructive) { asksToShut = true } }
        }
    }

    private func title(of question: Question?) -> Text {
        switch question {
        case .reason, nil: Text("Why skip?")
        case .yes: Text("They want the newsletter")
        case .address: Text("Address for the newsletter")
        }
    }

    private func ask(_ next: Question, _ start: String) { (answer, question) = (start, next) }

    private func take(_ question: Question) {
        let text = answer.trimmingCharacters(in: .whitespacesAndNewlines)
        switch question {
        case .reason: settle(.skipped, note: text)
        case .yes: mark(.accepted(email: text), String(localized: "Said yes to the newsletter"))
        case .address: mark(.newsletterEmail(text), String(localized: "Address saved"))
        }
    }

    /// Done with this one: on to the next.
    private func settle(_ status: SendStatus, note: String? = nil) {
        let before = person.status
        run {
            try await message.save()
            try await store.change(person.uid, .status(status, note: note))
            if status == .skipped {
                notices.say(String(localized: "\(Words.name(person.name)) skipped")) { [store, notices, uid = person.uid] in
                    do { try await store.change(uid, .status(before)) } catch { notices.complain(error) }
                }
            } else {
                notices.say(String(localized: "Marked as sent"))
            }
            next()
        }
    }

    private func mark(_ change: RecipientChange, _ done: String) {
        run {
            try await store.change(person.uid, change)
            notices.say(done)
        }
    }

    private func shut() {
        run {
            let undo = try await store.keepOut(person.uid)
            notices.say(String(localized: "\(Words.name(person.name)) will not be suggested any more")) { [store, notices] in
                do {
                    try await store.api.undo(undo)
                    await store.load()
                } catch {
                    notices.complain(error)
                }
            }
            next()
        }
    }

    private func copy(_ text: String) {
        Clipboard.copy(text)
        notices.say(String(localized: "Copied"))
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
