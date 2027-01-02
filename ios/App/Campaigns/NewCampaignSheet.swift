import SaudadeCore
import SwiftUI

/// What to show to people. The computer then chooses who, and the owner looks at each one.
struct NewCampaignSheet: View {
    private enum Link { case main, other }

    let api: API
    let done: @MainActor (CreatedCampaign) -> Void
    private let reconnects: Bool

    @State private var campaign: NewCampaign
    @State private var hasOther = false
    @State private var reading: Link?
    @State private var isSaving = false
    @State private var problem: String?
    @State private var readNote: String?
    @Environment(\.dismiss) private var dismiss

    private static let languages = ["pt", "en", "es", "it", "fr", "de"]

    init(api: API, kind: CampaignKind, done: @escaping @MainActor (CreatedCampaign) -> Void) {
        (self.api, self.done, reconnects) = (api, done, kind == .reconnect)
        _campaign = State(initialValue: NewCampaign(kind: kind))
    }

    var body: some View {
        NavigationStack {
            Form {
                if let problem {
                    Section { Label { Text(verbatim: problem) } icon: { Image(systemName: "exclamationmark.triangle") } }
                }
                if reconnects { reconnection } else { piece }
            }
            .onPaper()
            .disabled(isSaving || reading != nil)
            .navigationTitle(reconnects ? Text("Reconnect with people") : Text("New campaign"))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    if isSaving { ProgressView() } else { Button("Choose people", action: save).disabled(campaign.title.isEmpty).accessibilityIdentifier("choose-people") }
                }
            }
        }
        .interactiveDismissDisabled(isSaving)
    }

    private var reconnection: some View {
        Section {
            TextField("Title, only for you", text: $campaign.title).accessibilityIdentifier("campaign-title")
            languagePicker("Language", $campaign.language, none: "Each one's own")
        } footer: {
            Text("Your computer finds who was close to you and is far today. You look at each person and send the message yourself.")
        }
    }

    @ViewBuilder private var piece: some View {
        Section {
            address($campaign.url, of: .main)
        } header: {
            Text("Link")
        } footer: {
            if let readNote { Text(verbatim: readNote) } else { Text("Your computer opens the link and fills in the rest.") }
        }
        Section {
            TextField("Title", text: $campaign.title).accessibilityIdentifier("campaign-title")
            Picker("Kind", selection: $campaign.kind) {
                ForEach(CampaignKind.allCases.filter { $0 != .reconnect }) { Text(verbatim: Words.campaign($0.rawValue)).tag($0) }
            }
            languagePicker("Language", $campaign.language, none: "Find out")
        }
        Section {
            TextField("The text, or a few words about it", text: $campaign.text, axis: .vertical).lineLimit(4...10)
        } footer: {
            Text("People are chosen by this text. Only the model on your computer reads it.")
        }
        Section {
            Toggle("It has a version in another language", isOn: $hasOther)
            if hasOther {
                languagePicker("Its language", $campaign.otherLanguage, none: "Choose")
                TextField("Its title", text: $campaign.otherTitle)
                address($campaign.otherURL, of: .other)
            }
        } footer: {
            if hasOther { Text("Each person gets the link in the language you two speak.") }
        }
    }

    private func languagePicker(_ title: LocalizedStringKey, _ choice: Binding<String?>, none: LocalizedStringKey) -> some View {
        Picker(title, selection: choice) {
            Text(none).tag(String?.none)
            ForEach(Self.languages, id: \.self) { Text(verbatim: Words.language($0)).tag(String?.some($0)) }
        }
    }

    private func address(_ text: Binding<String>, of link: Link) -> some View {
        HStack {
            TextField("https://…", text: text).keyboardType(.URL).textInputAutocapitalization(.never).autocorrectionDisabled()
            if reading == link {
                ProgressView()
            } else {
                Button("Read it") { read(text.wrappedValue, link) }.buttonStyle(.bordered).disabled(text.wrappedValue.isEmpty)
            }
        }
    }

    private func read(_ address: String, _ link: Link) {
        (reading, problem) = (link, nil)
        Task {
            do {
                let found = try await api.readLink(address.trimmingCharacters(in: .whitespaces))
                if link == .main {
                    campaign.fill(found)
                    readNote = String(localized: "Read from \(found.site). Change what you want.")
                } else {
                    campaign.fillOther(found)
                }
            } catch {
                problem = Trouble(Failure(error)).detail
            }
            reading = nil
        }
    }

    private func save() {
        var campaign = campaign
        if !hasOther { (campaign.otherTitle, campaign.otherURL, campaign.otherLanguage) = ("", "", nil) }
        problem = campaign.problem.map(Self.words)
        guard problem == nil else { return }
        isSaving = true
        Task {
            do {
                let created = try await api.create(campaign)
                dismiss()
                done(created)
            } catch {
                problem = Trouble(Failure(error)).detail
                isSaving = false
            }
        }
    }

    private static func words(_ problem: NewCampaign.Problem) -> String {
        switch problem {
        case .noTitle: String(localized: "Give it a title.")
        case .badLink: String(localized: "A link starts with https:// or http://.")
        case .noOtherLanguage: String(localized: "Choose the language of the other version.")
        case .sameLanguage: String(localized: "The two versions have the same language. Choose the right one for each.")
        }
    }
}
