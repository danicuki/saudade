import SaudadeCore
import SwiftUI

/// Everybody of this date in each earlier year, and who usually writes around it.
struct ThisDayView: View {
    let api: API
    @State private var day = Loader<ThisDay>()

    var body: some View {
        Loaded(loader: day, retry: load) { found in
            if found.years.isEmpty && found.traditions.isEmpty {
                ContentUnavailableView("Nothing on this day", systemImage: "calendar",
                                       description: Text("No conversation of an earlier year falls on this date."))
            } else {
                list(found)
            }
        }
        .navigationTitle(Text(verbatim: (Day(day.value?.day) ?? Day()).monthAndDay))
        .task { if day.value == nil { await load() } }
    }

    private func list(_ found: ThisDay) -> some View {
        List {
            if let failure = day.failure { StaleRow(failure: failure, retry: load) }
            if !found.traditions.isEmpty {
                Section {
                    ForEach(found.traditions) { TraditionRow(person: $0) }
                } header: {
                    Text("You often talk around this date")
                }
            }
            ForEach(found.years.reversed()) { year in
                Section {
                    ForEach(year.people) { MomentRow(moment: $0) }
                } header: {
                    Text(verbatim: "\(year.year.formatted(.number.grouping(.never))) · \(String(localized: "\(year.yearsAgo) years ago"))")
                } footer: {
                    if year.more > 0 { Text("and \(year.more) more people") }
                }
            }
        }
        .onPaper()
        .pullToRefresh { await load() }
        .accessibilityIdentifier("this-day")
    }

    private func load() async {
        let now = Date()
        let minutes = TimeZone.current.secondsFromGMT(for: now) / 60
        await day.load { [api] in try await api.thisDay(Day(now).text, minutesFromUTC: minutes) }
    }
}

private struct TraditionRow: View {
    let person: ThisDay.Tradition

    var body: some View {
        NavigationLink(value: Route.person(uid: person.uid, name: person.name)) {
            FaceRow {
                Avatar(uid: person.uid, name: person.name, band: Band(code: person.circleCode), hasPhoto: person.hasPhoto)
            } content: {
                VStack(alignment: .leading, spacing: 3) {
                    Text(verbatim: Words.name(person.name)).font(.headline).bookish()
                    Text("in \(person.seasons) years since \(person.firstYear.formatted(.number.grouping(.never)))")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    if person.talkedThisYear {
                        SmallNote("You already talked this year", systemImage: "checkmark").foregroundStyle(.secondary)
                    }
                }
            }
        }
    }
}
