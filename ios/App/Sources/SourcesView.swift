import SaudadeCore
import SwiftUI

/// Where the history came from, and what the computer works out again from it.
struct SourcesView: View {
    @State private var store: SourcesStore
    @State private var asking: Asking?
    @Environment(Notices.self) private var notices

    init(api: API) { _store = State(initialValue: SourcesStore(api: api)) }

    /// A work that takes long or changes much, waiting for a yes.
    private enum Asking { case everything([SourcesPage.Link]), step(SourcesPage.Step) }

    var body: some View {
        Loaded(loader: store.page, retry: store.load) { page in
            List {
                if let failure = store.page.failure { StaleRow(failure: failure, retry: store.load) }
                everything(page)
                WorkSection(work: store.work, stop: { act { try await store.stop() } })
                steps(Text("Quick steps"), page.quick)
                steps(Text("With the local model"), page.heavy)
                archives(page.sources)
                if let voice = store.voice, voice.messages > 0 { VoiceSection(voice: voice, store: store) }
                ways(page.identities)
            }
            .onPaper()
            .pullToRefresh(store.load)
            .modifier(Questions(asking: $asking, run: run))
        }
        .navigationTitle("Sources")
        .task { await store.load() }
        .onDisappear { store.leave() }
        .accessibilityIdentifier("sources")
    }

    private func act(_ work: @escaping () async throws -> Void) {
        Task {
            do { try await work() } catch { notices.complain(error) }
        }
    }

    private func run(_ what: Asking) {
        act {
            switch what {
            case .everything: try await store.runAll()
            case .step(let step): try await store.run(step)
            }
        }
    }

    // MARK: Updates

    private func everything(_ page: SourcesPage) -> some View {
        Section {
            Button("Update everything", systemImage: "arrow.clockwise") { asking = .everything(page.chain) }
                .disabled(store.work.isRunning || page.chain.isEmpty)
                .accessibilityIdentifier("update-everything")
        } footer: {
            page.late > 0 ? Text("\(page.late) steps are out of date.") : Text("Everything is up to date.")
        }
    }

    @ViewBuilder private func steps(_ title: Text, _ steps: [SourcesPage.Step]) -> some View {
        if !steps.isEmpty {
            Section {
                ForEach(steps) { step in
                    StepRow(step: step, isBusy: store.work.isRunning) {
                        if step.usesModel { asking = .step(step) } else { run(.step(step)) }
                    }
                }
            } header: {
                title
            }
        }
    }

    private struct Questions: ViewModifier {
        @Binding var asking: Asking?
        let run: (Asking) -> Void
        @Environment(Session.self) private var session

        func body(content: Content) -> some View {
            content.confirmationDialog(title, isPresented: $asking.isPresent, titleVisibility: .visible, presenting: asking) { what in
                Button("Update") { run(what) }
            } message: { what in
                message(what)
            }
        }

        private var title: Text {
            if case .step(let step) = asking { Text("Update \(session.text(step.label))?") } else { Text("Update everything?") }
        }

        private func message(_ what: Asking) -> Text {
            switch what {
            case .everything(let chain):
                let names = chain.map { session.text($0.label) }.formatted(.list(type: .and))
                return chain.contains(where: \.goesOnline)
                    ? Text("After a safety copy, in order: \(names). Some of them ask the internet, as you set in Preferences.")
                    : Text("After a safety copy, in order: \(names).")
            case .step(let step):
                return step.time.map { Text("It uses the local model of your computer, for \($0).") } ?? Text("It uses the local model of your computer.")
            }
        }
    }

    // MARK: Archives

    @ViewBuilder private func archives(_ sources: [SourcesPage.Source]) -> some View {
        Section {
            ForEach(sources) { source in
                NavigationLink(value: Route.source(source)) { SourceRow(source: source) }.accessibilityIdentifier("source")
            }
            if sources.isEmpty { Text("Nothing was brought in yet.").foregroundStyle(.secondary) }
        } header: {
            Text("Archives")
        } footer: {
            Text("Bring new archives in on your computer.")
        }
    }

    @ViewBuilder private func ways(_ ways: [SourcesPage.Ways]) -> some View {
        if !ways.isEmpty {
            Section("Ways to reach people") {
                ForEach(ways) { way in
                    LabeledContent { Text(way.count, format: .number) } label: {
                        Label { Text(verbatim: Words.channel(way.kind)) } icon: { Image(systemName: Words.channelSymbol(way.kind)) }
                    }
                }
            }
        }
    }
}

private struct StepRow: View {
    let step: SourcesPage.Step
    let isBusy: Bool
    let update: @MainActor () -> Void
    @Environment(Session.self) private var session

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: step.isReady ? "checkmark.circle" : "clock.badge.exclamationmark")
                .foregroundStyle(step.isReady ? Color.secondary : Color.orange)
                .accessibilityLabel(step.isReady ? Text("Up to date") : Text("Out of date"))
            VStack(alignment: .leading, spacing: 2) {
                Text(verbatim: session.text(step.label))
                if let detail = step.detail { Text(verbatim: session.text(detail)).font(.footnote).foregroundStyle(.secondary) }
                if step.goesOnline { SmallNote("asks the internet", systemImage: "network").foregroundStyle(.secondary) }
            }
            .accessibilityElement(children: .combine)
            Spacer(minLength: 0)
            Button(action: update) { Text("Update") }
                .buttonStyle(.bordered)
                .controlSize(.small)
                .disabled(isBusy || !step.isAvailable)
                .accessibilityLabel(Text("Update \(session.text(step.label))"))
        }
    }
}

private struct SourceRow: View {
    let source: SourcesPage.Source

    var body: some View {
        Label {
            VStack(alignment: .leading, spacing: 2) {
                Text(verbatim: Words.archive(source.key))
                Group {
                    if let day = source.importedAt { Text("Brought in \(day.ago())") } else { Text("Brought in some time ago") }
                }
                .font(.footnote)
                .foregroundStyle(.secondary)
            }
        } icon: {
            Image(systemName: Words.archiveSymbol(source.key))
        }
        .accessibilityElement(children: .combine)
    }
}

// MARK: Voice messages

/// How many voice messages have their words, and the work that writes the others.
private struct VoiceSection: View {
    let voice: VoiceStatus
    let store: SourcesStore
    @Environment(Notices.self) private var notices

    var body: some View {
        Section {
            LabeledContent("With their words") { Text("\(voice.written) of \(voice.messages)") }
            if let job = voice.job, job.isRunning {
                running(job)
            } else if voice.engine.isReady {
                if voice.pending > 0 { Button("Write out \(voice.pending) messages", systemImage: "waveform") { write(false) } }
                if voice.failed > 0 { Button("Try the \(voice.failed) that failed again", systemImage: "arrow.clockwise") { write(true) } }
            }
            NavigationLink(value: Route.messages(spoken, title: String(localized: "Voice messages"))) { Text("See the voice messages") }
        } header: {
            Text("Voice messages")
        } footer: {
            footer
        }
    }

    private var spoken: MessagesQuery {
        var query = MessagesQuery()
        query.voice = .voice
        return query
    }

    @ViewBuilder private func running(_ job: VoiceStatus.Job) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            if let progress = job.progress { ProgressView(value: progress) } else { ProgressView() }
            Group {
                if job.isDownload { Text("Your computer is downloading the model that hears.") } else { Text("Your computer is listening to them…") }
            }
            .font(.subheadline)
        }
        .accessibilityElement(children: .combine)
        if !job.isDownload {
            Button("Stop", systemImage: "stop.circle") { act { try await store.stopVoices() } }.disabled(job.isStopping)
        }
    }

    @ViewBuilder private var footer: some View {
        if !voice.engine.isReady {
            Text("Your computer has no model that hears yet: choose one there, in Sources.")
        } else if voice.job?.hasFailed == true {
            Text("The last time it stopped on an error. What was written is kept.")
        } else if voice.pending > 0, voice.pendingSeconds > 0 {
            Text("\(Words.duration(voice.pendingSeconds)) to hear. No sound leaves your computer.")
        } else {
            Text("No sound leaves your computer.")
        }
    }

    private func write(_ failedToo: Bool) { act { try await store.writeVoices(failedToo: failedToo) } }

    private func act(_ work: @escaping () async throws -> Void) {
        Task {
            do { try await work() } catch { notices.complain(error) }
        }
    }
}

// MARK: One archive

/// What one archive brought, and the way to its messages.
struct SourceView: View {
    let source: SourcesPage.Source

    var body: some View {
        List {
            Section {
                if let day = source.importedAt { LabeledContent("Brought in") { Text(verbatim: day.long) } }
                if let first = source.first, let last = source.last {
                    LabeledContent("From") { Text(verbatim: first.long) }
                    LabeledContent("Until") { Text(verbatim: last.long) }
                }
            }
            Section {
                number(Text("Messages"), source.messages)
                number(Text("Conversations"), source.conversations)
                number(Text("Groups"), source.groups)
                number(Text("People"), source.people)
                number(Text("Contact cards"), source.cards)
                number(Text("Likes, comments and friendships"), source.signals)
            }
            if let channel = source.channel {
                Section {
                    NavigationLink(value: Route.messages(messages(channel), title: Words.archive(source.key))) { Text("See the messages") }
                }
            }
            if let voice = source.voice, voice.messages > 0 { voices(voice) }
        }
        .onPaper()
        .navigationTitle(Text(verbatim: Words.archive(source.key)))
    }

    @ViewBuilder private func number(_ title: Text, _ count: Int) -> some View {
        if count > 0 { LabeledContent { Text(count, format: .number) } label: { title } }
    }

    private func messages(_ channel: String, voice: MessagesQuery.Voice = .all) -> MessagesQuery {
        var query = MessagesQuery()
        query.channels = [channel]
        query.voice = voice
        return query
    }

    private func voices(_ voice: SourcesPage.Voice) -> some View {
        Section {
            number(Text("Voice messages"), voice.messages)
            number(Text("With the sound"), voice.withSound)
            if voice.seconds > 0 { LabeledContent("Length") { Text(verbatim: Words.duration(voice.seconds)) } }
            if let channel = source.channel {
                NavigationLink(value: Route.messages(messages(channel, voice: voice.withSound > 0 ? .audio : .voice), title: Words.archive(source.key))) { Text("See the voice messages") }
            }
        } header: {
            Text("Voice messages")
        } footer: {
            if voice.withoutSound > 0 { howToBringSound }
        }
    }

    private var howToBringSound: Text {
        switch source.key {
        case "whatsapp": Text("For the sound that is missing, export the conversation with media in WhatsApp, or bring WhatsApp in again on your Mac with the voice messages.")
        case "telegram": Text("For the sound that is missing, choose voice messages when you export in Telegram Desktop.")
        case "facebook", "instagram": Text("For the sound that is missing, include media files when you ask for your data, and bring in every part of it.")
        case "signal": Text("The sound of Signal's voice messages is not brought in yet: only the message and its length.")
        default: Text("Some voice messages came without their sound.")
        }
    }
}

extension Words {
    /// The name of an archive, as a title.
    static func archive(_ key: String) -> String { key == "agenda" ? String(localized: "Address book") : channel(key) }
    static func archiveSymbol(_ key: String) -> String { key == "agenda" ? "person.crop.rectangle.stack.fill" : channelSymbol(key) }
}
