import SaudadeCore
import SwiftUI

/// The owner's rules, by subject, with a search in all of them.
struct PreferencesView: View {
    @State private var store: PreferencesStore
    @State private var words = ""
    @State private var onlyChanged = false

    init(api: API) { _store = State(initialValue: PreferencesStore(api: api)) }

    var body: some View {
        Loaded(loader: store.page, retry: store.load) { page in
            List {
                if let failure = store.page.failure { StaleRow(failure: failure, retry: store.load) }
                FollowSection(store: store)
                if words.isEmpty && !onlyChanged { subjects(page) } else { found(page.found(words, onlyChanged: onlyChanged)) }
            }
            .onPaper()
            .pullToRefresh(store.load)
        }
        .navigationTitle("Preferences")
        .searchable(text: $words, prompt: Text("Search the preferences"))
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button("Only what I changed", systemImage: onlyChanged ? "line.3.horizontal.decrease.circle.fill" : "line.3.horizontal.decrease.circle") { onlyChanged.toggle() }
                    .accessibilityAddTraits(onlyChanged ? .isSelected : [])
            }
        }
        .task { if store.page.value == nil { await store.load() } }
        .tellsTrouble(of: store)
        .accessibilityIdentifier("preferences")
    }

    private func subjects(_ page: Preferences) -> some View {
        Section {
            ForEach(page.groups) { group in
                NavigationLink(value: Route.preferenceGroup(store, group)) {
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(verbatim: group.label)
                            Text(verbatim: group.help).font(.footnote).foregroundStyle(.secondary).lineLimit(2)
                        }
                        Spacer(minLength: 0)
                        let changed = page.changed(in: group)
                        if changed > 0 { Text("\(changed) changed").font(.footnote).foregroundStyle(.tint) }
                    }
                    .accessibilityElement(children: .combine)
                }
                .accessibilityIdentifier("preference-group")
            }
        } footer: {
            Text("Saved on your computer, as you change them.")
        }
    }

    @ViewBuilder private func found(_ groups: [(group: Preferences.Group, settings: [Preferences.Setting])]) -> some View {
        if groups.isEmpty {
            Section { Text("No preference found.").foregroundStyle(.secondary) }
        }
        ForEach(groups, id: \.group.id) { found in
            ForEach(found.settings) { setting in
                SettingSection(store: store, setting: setting, title: setting == found.settings.first ? found.group.label : nil)
            }
        }
    }
}

/// The preferences of one subject.
struct PreferenceGroupView: View {
    let store: PreferencesStore
    let group: Preferences.Group

    var body: some View {
        List {
            FollowSection(store: store)
            Section { Text(verbatim: group.help).font(.subheadline).foregroundStyle(.secondary) }
            ForEach((store.page.value?.settings ?? []).filter { $0.group == group.key }) { SettingSection(store: store, setting: $0, title: nil) }
        }
        .onPaper()
        .navigationTitle(Text(verbatim: group.label))
        .tellsTrouble(of: store)
        .accessibilityIdentifier("preferences-of-a-group")
    }
}

extension View {
    /// Says why a change was not saved, in whatever screen of the preferences is open.
    func tellsTrouble(of store: PreferencesStore) -> some View { modifier(TellsTrouble(store: store)) }
}

private struct TellsTrouble: ViewModifier {
    let store: PreferencesStore
    @Environment(Notices.self) private var notices

    func body(content: Content) -> some View {
        content.onChange(of: store.trouble) {
            guard let trouble = store.trouble else { return }
            notices.complain(trouble)
            store.trouble = nil
        }
    }
}

// MARK: What follows a change

/// The results still follow the old rules: what has to be worked out again, and the button that does it.
struct FollowSection: View {
    let store: PreferencesStore
    @Environment(Session.self) private var session
    @Environment(Notices.self) private var notices

    var body: some View {
        WorkSection(work: store.work)
        if !store.steps.isEmpty, !store.work.isRunning {
            Section {
                ForEach(store.steps) { step in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(verbatim: session.text(step.label))
                        if step.goesOnline { SmallNote("asks the internet", systemImage: "network").foregroundStyle(.secondary) }
                    }
                }
                Button("Update the results", systemImage: "arrow.clockwise", action: apply)
            } header: {
                Text("Your results still follow the old preferences")
            } footer: {
                if store.steps.contains(where: \.goesOnline) { Text("Every question to the internet is written down on your computer before it goes out.") }
            }
        }
    }

    private func apply() {
        Task {
            do { try await store.apply() } catch { notices.complain(error) }
        }
    }
}

// MARK: One preference

/// One preference with its explanation, and the way back to the usual value.
private struct SettingSection: View {
    let store: PreferencesStore
    let setting: Preferences.Setting
    /// The subject, above its first one in a search.
    let title: String?
    @Environment(Session.self) private var session
    @Environment(Notices.self) private var notices

    var body: some View {
        Section {
            SettingRow(store: store, setting: setting)
            if setting.isChanged, setting.key != "me" {
                Button("Back to the usual: \(Words.setting(setting, setting.usual))", action: reset).font(.subheadline)
            }
        } header: {
            if let title { Text(verbatim: title) }
        } footer: {
            VStack(alignment: .leading, spacing: 4) {
                Text(verbatim: setting.help)
                if let problem = setting.problem { Text("The value in the file does not work, and the usual one is used: \(session.text(problem))").foregroundStyle(.orange) }
            }
        }
    }

    private func reset() {
        Task {
            do { try await store.save(setting.key, setting.usual) } catch { notices.complain(error) }
        }
    }
}

private struct SettingRow: View {
    @Bindable var store: PreferencesStore
    let setting: Preferences.Setting

    var body: some View {
        switch setting.kind {
        case .bool where setting.goesOnline:
            OnlineSwitch(store: store, setting: setting)
        case .bool:
            Toggle(isOn: $store[isOn: setting.key]) { Text(verbatim: setting.label) }
        case .choice:
            Picker(selection: $store[chosen: setting.key]) {
                ForEach(setting.choices) { Text(verbatim: $0.label).tag($0.value) }
            } label: {
                Text(verbatim: setting.label)
            }
        default:
            if setting.key == "me" {
                NavigationLink(value: Route.ownAddresses(store)) { line(store.own.value.map { $0.addresses(.mine).map(\.email).formatted(.list(type: .and)) } ?? "") }
            } else {
                NavigationLink(value: Route.preference(store, setting.key)) { line(Words.setting(setting, store.value(setting))) }
            }
        }
    }

    private func line(_ value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(verbatim: setting.label)
            Text(verbatim: value).font(.subheadline).foregroundStyle(.secondary).lineLimit(2)
        }
        .accessibilityElement(children: .combine)
    }
}

/// A switch that lets the computer ask something of the internet: turning it on takes a second yes.
private struct OnlineSwitch: View {
    @Bindable var store: PreferencesStore
    let setting: Preferences.Setting
    @State private var isOn: Bool
    @State private var asks = false

    init(store: PreferencesStore, setting: Preferences.Setting) {
        (self.store, self.setting) = (store, setting)
        _isOn = State(initialValue: store[isOn: setting.key])
    }

    var body: some View {
        Toggle(isOn: $isOn) { Text(verbatim: setting.label) }
            .onChange(of: isOn) {
                if isOn, !store[isOn: setting.key] { asks = true } else { store[isOn: setting.key] = isOn }
            }
            .onChange(of: store[isOn: setting.key]) { isOn = store[isOn: setting.key] }
            .onChange(of: asks) { if !asks { isOn = store[isOn: setting.key] } }
            .confirmationDialog("Let your computer ask the internet?", isPresented: $asks, titleVisibility: .visible) {
                Button("Turn on") { store[isOn: setting.key] = true }
            } message: {
                Text(verbatim: setting.help)
            }
    }
}

extension Words {
    /// A value of a preference, as its line shows it.
    static func setting(_ setting: Preferences.Setting, _ value: JSONValue) -> String {
        switch value {
        case .bool(let isOn): return isOn ? String(localized: "on") : String(localized: "off")
        case .whole(let number): return number.formatted()
        case .number(let number): return number.formatted()
        default:
            let names = setting.names(value)
            return names.isEmpty ? String(localized: "none") : names.joined(separator: setting.kind == .order ? " → " : ", ")
        }
    }
}
