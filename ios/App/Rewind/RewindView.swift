import Charts
import SaudadeCore
import SwiftUI

/// The owner's life told in people: every year, and who marked each time.
struct RewindView: View {
    let api: API
    @State private var life = Loader<Life>()
    @State private var picked: Int?

    var body: some View {
        Loaded(loader: life, retry: load) { life in
            if life.years.isEmpty {
                ContentUnavailableView("Nothing to tell yet", systemImage: "clock.arrow.circlepath",
                                       description: Text("Your life in people appears here after your first archive comes in."))
            } else {
                list(life)
            }
        }
        .navigationTitle("Rewind")
        .task { if life.value == nil { await load() } }
        .accessibilityIdentifier("rewind")
    }

    private func load() async { await life.load { [api] in try await api.life() } }

    private func list(_ found: Life) -> some View {
        List {
            if let failure = life.failure { StaleRow(failure: failure, retry: load) }
            chart(found)
            Section {
                NavigationLink(value: Route.thisDay) { Label("This day in other years", systemImage: "calendar") }
            }
            eras(found)
            Section("Year by year") {
                ForEach(found.years.reversed()) { year in
                    NavigationLink(value: Route.rewindYear(year.year)) { YearRow(year: year) }.accessibilityIdentifier("life-year")
                }
            }
            Section {
                DisclosureGroup("How this is counted") {
                    Group {
                        Text("Only people you talked with in both directions. Companies, lists and groups are left out.")
                        if found.namesKeptOut {
                            Text("People you keep out of the suggestions appear here. You can change it in Preferences.")
                        } else {
                            Text("People you do not want to contact count in the numbers and are not named. You can change it in Preferences.")
                        }
                    }
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                }
            }
        }
        .onPaper()
        .pullToRefresh(load)
    }

    // MARK: Every year

    private func chart(_ found: Life) -> some View {
        Section {
            VStack(alignment: .leading, spacing: 8) {
                caption(found).font(.subheadline).foregroundStyle(.secondary)
                Chart(found.years) { year in
                    bar(year, year.known, String(localized: "Already known")).foregroundStyle(Color.ember.opacity(0.45))
                    bar(year, year.new, String(localized: "New that year")).foregroundStyle(Color.ember)
                }
                .years(found.years.map(\.year), picked: $picked)
                HStack(spacing: 16) {
                    LegendMark(title: Text("Already known"), color: Color.ember.opacity(0.45))
                    LegendMark(title: Text("New that year"), color: Color.ember)
                }
            }
            if let picked, found.years.contains(where: { $0.year == picked }) {
                NavigationLink(value: Route.rewindYear(picked)) { Text("Open \(Words.plainYear(picked))") }
            }
        } footer: {
            Text("The people you talked with, from \(Words.plainYear(found.first)) to \(Words.plainYear(found.last)).")
        }
    }

    private func bar(_ year: Life.Year, _ people: Int, _ what: String) -> some ChartContent {
        BarMark(x: .value("Year", year.year), y: .value("People", people))
            .opacity(picked == nil || picked == year.year ? 1 : 0.35)
            .accessibilityLabel(Text(verbatim: "\(Words.plainYear(year.year)), \(what)"))
    }

    private func caption(_ found: Life) -> Text {
        guard let year = found.years.first(where: { $0.year == picked }) else { return Text("Touch a year to see its people") }
        return Text("\(year.people) people in \(Words.plainYear(year.year))")
    }

    // MARK: Who marked each time

    @ViewBuilder private func eras(_ found: Life) -> some View {
        if !found.eras.lanes.isEmpty {
            Section {
                ForEach(found.eras.lanes) { lane in
                    NavigationLink(value: Route.person(uid: lane.person.uid, name: lane.person.name)) { LaneRow(lane: lane, life: found) }
                }
            } header: {
                Text("Who marked each time")
            } footer: {
                Text("The height is the days with contact in the year. Strong colour: among the three closest of that year.")
            }
        }
    }
}

private struct LegendMark: View {
    let title: Text
    let color: Color

    var body: some View {
        HStack(spacing: 6) {
            RoundedRectangle(cornerRadius: 2).fill(color).frame(width: 10, height: 10)
            title
        }
        .font(.footnote)
        .foregroundStyle(.secondary)
        .accessibilityHidden(true)
    }
}

private struct YearRow: View {
    let year: Life.Year

    var body: some View {
        HStack {
            Text(verbatim: Words.plainYear(year.year)).font(.headline).bookish()
            Spacer()
            VStack(alignment: .trailing, spacing: 2) {
                Text("\(year.people) people")
                if year.new > 0 { Text("\(year.new) new").font(.footnote).foregroundStyle(.tint) }
            }
            .foregroundStyle(.secondary)
        }
        .accessibilityElement(children: .combine)
    }
}

/// Somebody, and how present they were in each year of the owner's life.
private struct LaneRow: View {
    let lane: Life.Lane
    let life: Life

    var body: some View {
        FaceRow {
            Avatar(uid: lane.person.uid, name: lane.person.name, band: Band(code: lane.circleCode), hasPhoto: lane.person.hasPhoto)
        } content: {
            VStack(alignment: .leading, spacing: 3) {
                Text(verbatim: Words.name(lane.person.name)).font(.headline).bookish()
                Text(verbatim: details).font(.footnote).foregroundStyle(.secondary)
                LaneDrawing(lane: lane, first: life.first, last: life.last, most: life.eras.most).frame(height: 24).accessibilityHidden(true)
            }
        }
        .accessibilityElement(children: .combine)
    }

    private var details: String {
        let years = Words.years(lane.from, lane.to) ?? ""
        return lane.firstPlaces > 0 ? "\(years) · \(String(localized: "first place in \(lane.firstPlaces) years"))" : years
    }
}

private struct LaneDrawing: View {
    let lane: Life.Lane
    let first: Int
    let last: Int
    let most: Int

    var body: some View {
        Canvas { context, size in
            let step = size.width / CGFloat(max(1, last - first + 1))
            for year in lane.years where year.days > 0 && year.year >= first && year.year <= last {
                // The square root keeps a year with few days in sight.
                let share = CGFloat(min(1, Double(year.days) / Double(max(1, most))).squareRoot())
                let height = max(2, size.height * share)
                let bar = CGRect(x: step * CGFloat(year.year - first), y: size.height - height, width: max(1, step - 1), height: height)
                context.fill(Path(bar), with: .color(year.rank == nil ? Color.ember.opacity(0.3) : Color.ember))
            }
        }
    }
}
