import SaudadeCore
import SwiftUI

/// The editor of a preference that needs more than a switch. It is saved with its button.
struct PreferenceEditor: View {
    let store: PreferencesStore
    let key: String

    var body: some View {
        if let setting = store.page.value?.setting(key) {
            Group {
                switch setting.kind {
                case .int: NumberEditor(store: store, setting: setting)
                case .list: LinesEditor(store: store, setting: setting)
                case .multi, .order: ChoicesEditor(store: store, setting: setting)
                default: TextLineEditor(store: store, setting: setting)
                }
            }
            .navigationTitle(Text(verbatim: setting.label))
            .navigationBarTitleDisplayMode(.inline)
        }
    }
}

extension View {
    /// The button that saves `value` and closes the editor. nil: what is written cannot be saved.
    fileprivate func saves(_ value: JSONValue?, of setting: Preferences.Setting, in store: PreferencesStore) -> some View {
        modifier(SavesPreference(value: value, setting: setting, store: store))
    }
}

private struct SavesPreference: ViewModifier {
    let value: JSONValue?
    let setting: Preferences.Setting
    let store: PreferencesStore
    @State private var isSaving = false
    @Environment(\.dismiss) private var dismiss
    @Environment(Notices.self) private var notices

    func body(content: Content) -> some View {
        content
            .onPaper()
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save", action: save).disabled(isSaving || value == nil || value == setting.value)
                }
            }
    }

    private func save() {
        guard let value else { return }
        isSaving = true
        Task {
            defer { isSaving = false }
            do {
                try await store.save(setting.key, value)
                dismiss()
            } catch {
                notices.complain(error)
            }
        }
    }
}

private struct NumberEditor: View {
    let store: PreferencesStore
    let setting: Preferences.Setting
    @State private var text: String

    init(store: PreferencesStore, setting: Preferences.Setting) {
        (self.store, self.setting) = (store, setting)
        if case .whole(let number) = setting.value { _text = State(initialValue: String(number)) } else { _text = State(initialValue: "") }
    }

    private var low: Int { setting.low ?? 0 }
    private var high: Int { max(low, setting.high ?? .max) }
    private var number: Int? { Int(text.trimmingCharacters(in: .whitespaces)).flatMap { (low...high).contains($0) ? $0 : nil } }

    var body: some View {
        List {
            Section {
                HStack {
                    TextField(text: $text) { Text(verbatim: setting.label) }.keyboardType(.numberPad)
                    Stepper { Text(verbatim: setting.label) } onIncrement: { step(1) } onDecrement: { step(-1) }.labelsHidden()
                }
            } footer: {
                VStack(alignment: .leading, spacing: 4) {
                    Text("From \(low.formatted()) to \(high.formatted())").foregroundStyle(number == nil ? Color.red : Color.secondary)
                    Text(verbatim: setting.help)
                }
            }
        }
        .saves(number.map(JSONValue.whole), of: setting, in: store)
    }

    private func step(_ by: Int) { text = String(min(high, max(low, (Int(text) ?? low) + by))) }
}

private struct TextLineEditor: View {
    let store: PreferencesStore
    let setting: Preferences.Setting
    @State private var text: String

    init(store: PreferencesStore, setting: Preferences.Setting) {
        (self.store, self.setting) = (store, setting)
        _text = State(initialValue: setting.value.texts.first ?? "")
    }

    var body: some View {
        List {
            Section {
                TextField(text: $text, prompt: Text(verbatim: setting.example)) { Text(verbatim: setting.label) }.asWritten()
            } footer: {
                Text(verbatim: setting.help)
            }
        }
        .saves(.text(text.trimmingCharacters(in: .whitespacesAndNewlines)), of: setting, in: store)
    }
}

/// Words or addresses, one in each line.
private struct LinesEditor: View {
    let store: PreferencesStore
    let setting: Preferences.Setting
    @State private var lines: [String]
    @State private var new = ""

    init(store: PreferencesStore, setting: Preferences.Setting) {
        (self.store, self.setting) = (store, setting)
        _lines = State(initialValue: setting.value.texts)
    }

    private var written: String { new.trimmingCharacters(in: .whitespacesAndNewlines) }

    var body: some View {
        List {
            Section {
                ForEach(lines, id: \.self) { line in
                    Text(verbatim: line).swipeActions { Button("Take out", systemImage: "minus.circle") { lines.removeAll { $0 == line } }.tint(.red) }
                        .contextMenu { Button("Take out", systemImage: "minus.circle") { lines.removeAll { $0 == line } } }
                }
                HStack {
                    TextField(text: $new, prompt: Text(verbatim: setting.example)) { Text("New line") }.asWritten().onSubmit(add)
                    Button("Add", action: add).disabled(written.isEmpty)
                }
            } footer: {
                Text(verbatim: setting.help)
            }
        }
        // What is written and not yet added counts too.
        .saves(.list((written.isEmpty || lines.contains(written) ? lines : lines + [written]).map(JSONValue.text)), of: setting, in: store)
    }

    private func add() {
        if !written.isEmpty, !lines.contains(written) { lines.append(written) }
        new = ""
    }
}

/// Some of the choices, and for a preference about order, which one comes first.
private struct ChoicesEditor: View {
    let store: PreferencesStore
    let setting: Preferences.Setting
    @State private var choices: [Preferences.Choice]
    @State private var picked: Set<String>

    init(store: PreferencesStore, setting: Preferences.Setting) {
        (self.store, self.setting) = (store, setting)
        let chosen = setting.value.texts
        // The chosen ones first, in their order.
        let first = chosen.compactMap { value in setting.choices.first { $0.value == value } }
        _choices = State(initialValue: setting.kind == .order ? first + setting.choices.filter { !chosen.contains($0.value) } : setting.choices)
        _picked = State(initialValue: Set(chosen))
    }

    var body: some View {
        List {
            Section {
                ForEach(choices) { choice in
                    Button { toggle(choice) } label: { ChoiceLine(name: choice.label, isPicked: picked.contains(choice.value)) }
                        .foregroundStyle(.primary)
                        .accessibilityAddTraits(picked.contains(choice.value) ? .isSelected : [])
                        .accessibilityActions {
                            if setting.kind == .order {
                                Button("Move up") { move(choice, by: -1) }
                                Button("Move down") { move(choice, by: 1) }
                            }
                        }
                        .moveDisabled(setting.kind != .order)
                }
                .onMove { choices.move(fromOffsets: $0, toOffset: $1) }
            } footer: {
                VStack(alignment: .leading, spacing: 4) {
                    if setting.kind == .order { Text("Hold a line and drag it to change the order.") }
                    Text(verbatim: setting.help)
                }
            }
        }
        .saves(.list(choices.map(\.value).filter(picked.contains).map(JSONValue.text)), of: setting, in: store)
    }

    private func toggle(_ choice: Preferences.Choice) {
        if picked.remove(choice.value) == nil { picked.insert(choice.value) }
    }

    private func move(_ choice: Preferences.Choice, by places: Int) {
        guard let at = choices.firstIndex(of: choice), choices.indices.contains(at + places) else { return }
        choices.swapAt(at, at + places)
    }
}

private struct ChoiceLine: View {
    let name: String
    let isPicked: Bool

    var body: some View {
        HStack {
            Text(verbatim: name)
            Spacer()
            if isPicked { Image(systemName: "checkmark").foregroundStyle(.tint).accessibilityHidden(true) }
        }
        .contentShape(.rect)
    }
}

extension View {
    /// For addresses and names of programs: nothing is corrected or capitalized.
    func asWritten() -> some View { textInputAutocapitalization(.never).autocorrectionDisabled() }
}
