import SaudadeCore
import SwiftUI

/// The large groups of the owner's life, the most present today first.
struct CirclesView: View {
    let api: API
    @State private var page = Loader<CirclesPage>()
    @State private var work: MapWork
    @State private var words = ""
    @State private var order = CircleOrder.today
    @State private var showsHidden = false
    @State private var naming: CircleName?
    @Environment(Notices.self) private var notices

    init(api: API) {
        self.api = api
        _work = State(initialValue: MapWork(api: api))
    }

    var body: some View {
        Loaded(loader: page, retry: load) { found in
            if !found.isBuilt || found.circles.isEmpty { empty(found) } else { list(found) }
        }
        .navigationTitle("Circles")
        .searchable(text: $words, prompt: Text("Circle, group, or domain"))
        .autocorrectionDisabled()
        .toolbar { ToolbarItem(placement: .topBarTrailing) { menu } }
        .renaming($naming, api: api, done: load)
        .task {
            await load()
            await work.look()
        }
        .onChange(of: work.outcome) { if work.outcome != nil { Task { await load() } } }
        .accessibilityIdentifier("circles")
    }

    private var menu: some View {
        Menu("Sort", systemImage: "arrow.up.arrow.down") {
            Picker("Sort by", selection: $order) {
                Text("Most present today").tag(CircleOrder.today)
                Text("Largest").tag(CircleOrder.size)
                Text("Newest").tag(CircleOrder.newest)
                Text("Oldest").tag(CircleOrder.oldest)
            }
            Toggle("Show the hidden ones", isOn: $showsHidden)
        }
    }

    private func empty(_ found: CirclesPage) -> some View {
        List {
            Section {
                Text(found.isBuilt ? "No circle was found." : "The circles were not worked out yet.").font(.headline)
                if !work.isRunning {
                    Button("Work them out now", systemImage: "arrow.triangle.2.circlepath") { run { try await $0.applyDecisions() } }
                }
            } footer: {
                Text("A circle joins the groups, email lists, domains and companies that hold the same people.")
            }
            WorkSection(work: work)
        }
        .onPaper()
    }

    private func list(_ found: CirclesPage) -> some View {
        let shown = order.sort(found.circles.filter { showsHidden || !$0.isHidden }.holding(words))
        return List {
            if let failure = page.failure { StaleRow(failure: failure, retry: load) }
            if found.inOtherLanguage > 0, !work.isRunning {
                Section {
                    Button("Write the names again in this language", systemImage: "character.bubble") { run { try await $0.rewriteCircles() } }
                } footer: {
                    Text("\(found.inOtherLanguage) names are in another language. The model on your computer writes them.")
                }
            }
            WorkSection(work: work)
            Section {
                ForEach(shown) { circle in
                    NavigationLink(value: Route.circle(key: circle.key, name: circle.name)) { CircleRow(circle: circle) }
                        .accessibilityIdentifier("circle-row")
                        .swipeActions {
                            Button(circle.isHidden ? "Show" : "Hide", systemImage: circle.isHidden ? "eye" : "eye.slash") { hide(circle) }.tint(.indigo)
                        }
                        .contextMenu {
                            Button("Rename", systemImage: "pencil") { naming = CircleName(circle) }
                            Button(circle.isHidden ? "Show" : "Hide", systemImage: circle.isHidden ? "eye" : "eye.slash") { hide(circle) }
                        }
                }
            } header: {
                Text("\(shown.count) circles")
            }
        }
        .overlay { if shown.isEmpty, !words.isEmpty { ContentUnavailableView.search(text: words) } }
        .onPaper()
        .pullToRefresh(load)
    }

    private func run(_ begin: @escaping @MainActor (API) async throws -> Started) {
        Task { do { try await work.start(begin) } catch { notices.complain(error) } }
    }

    private func hide(_ circle: SocialCircle) {
        let hidden = !circle.isHidden
        Task {
            do {
                try await api.hideCircle(circle.key, hidden)
                await load()
                notices.say(hidden ? String(localized: "“\(Words.circle(circle.name))” is hidden") : String(localized: "“\(Words.circle(circle.name))” shows again")) {
                    do {
                        try await api.hideCircle(circle.key, !hidden)
                        await load()
                    } catch {
                        notices.complain(error)
                    }
                }
            } catch {
                notices.complain(error)
            }
        }
    }

    private func load() async { await page.load { [api] in try await api.circles() } }
}

/// One circle of the list: its name, its years, and the faces closest today.
private struct CircleRow: View {
    let circle: SocialCircle
    @Environment(\.bands) private var bands
    @Environment(\.dynamicTypeSize) private var letters

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(verbatim: Words.circle(circle.name)).font(.headline).bookish()
                    if circle.isHidden { Image(systemName: "eye.slash").font(.footnote).foregroundStyle(.secondary).accessibilityLabel("hidden") }
                }
                Text(verbatim: [String(localized: "\(circle.size) people"), Words.years(circle.firstYear, circle.lastYear)].compactMap { $0 }.joined(separator: " · "))
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                if circle.close > 0 {
                    Text("\(circle.close) close today").font(.subheadline).foregroundStyle(Band.close.color)
                } else if circle.present > 0 {
                    Text("\(circle.present) present today").font(.subheadline).foregroundStyle(Band.present.color)
                }
            }
            HStack(spacing: -10) {
                ForEach(circle.faces.prefix(letters.isAccessibilitySize ? 4 : 6)) { face in
                    Avatar(uid: face.uid, name: face.name, band: bands.band(face), hasPhoto: face.hasPhoto, side: 34)
                        .background(Color(uiColor: .secondarySystemGroupedBackground), in: .circle)
                }
            }
        }
        .padding(.vertical, 2)
        .accessibilityElement(children: .combine)
    }
}

/// The name of a circle while it is changed.
struct CircleName: Identifiable {
    let key: String
    let autoName: String
    var name: String
    var id: String { key }

    init(_ circle: SocialCircle) { (key, autoName, name) = (circle.key, circle.autoName, circle.name) }
    init(_ circle: CirclePage) { (key, autoName, name) = (circle.key, circle.autoName, circle.name) }
}

extension View {
    /// A small window that asks for the name of a circle.
    func renaming(_ circle: Binding<CircleName?>, api: API, done: @escaping @MainActor () async -> Void) -> some View {
        sheet(item: circle) { RenameCircleSheet(circle: $0, api: api, done: done) }
    }
}

private struct RenameCircleSheet: View {
    @State var circle: CircleName
    let api: API
    let done: @MainActor () async -> Void
    @State private var isSaving = false
    @State private var failure: Failure?
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                if let failure {
                    Section { Label(Trouble(failure).title, systemImage: Trouble(failure).symbol) } footer: { Text(verbatim: Trouble(failure).detail) }
                }
                Section {
                    TextField("Name", text: $circle.name).submitLabel(.done).onSubmit(save)
                } footer: {
                    if circle.autoName.isEmpty {
                        Text("Empty goes back to the automatic name.")
                    } else {
                        Text("Empty goes back to the automatic name, “\(circle.autoName)”.")
                    }
                }
            }
            .onPaper()
            .disabled(isSaving)
            .navigationTitle("Name of the circle")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) { if isSaving { ProgressView() } else { Button("Save", action: save) } }
            }
        }
        .presentationDetents([.medium])
    }

    private func save() {
        guard !isSaving else { return }
        isSaving = true
        failure = nil
        Task {
            do {
                let name = circle.name.trimmingCharacters(in: .whitespacesAndNewlines)
                try await api.renameCircle(circle.key, to: name == circle.autoName ? "" : name)
                await done()
                dismiss()
            } catch {
                failure = Failure(error)
                isSaving = false
            }
        }
    }
}

extension Words {
    static func circle(_ name: String) -> String { name.isEmpty ? String(localized: "Circle without a name") : name }

    static func years(_ first: Int?, _ last: Int?) -> String? { years(first.map(String.init), last.map(String.init)) }

    /// What kind of thing holds the people of a circle.
    static func circleSource(_ kind: String) -> String {
        switch kind {
        case "list": String(localized: "email list")
        case "domain": String(localized: "email domain")
        case "org": String(localized: "company")
        default: String(localized: "\(channel(kind)) group")
        }
    }

    static func circleSourceSymbol(_ kind: String) -> String {
        switch kind {
        case "list": "list.bullet"
        case "domain": "at"
        case "org": "building.2"
        default: channelSymbol(kind)
        }
    }
}
