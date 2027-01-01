import SaudadeCore
import SwiftUI

/// Which people the map of the world counts.
struct PlacesFilter: Hashable {
    var circle = ""
    var role = ""

    /// The list of these people in a place.
    func people(_ place: (inout PeopleQuery) -> Void) -> PeopleQuery {
        var query = PeopleQuery()
        (query.circle, query.role) = (circle, role)
        place(&query)
        return query
    }
}

/// Where people live: the map of the world, and the countries and cities in words.
struct PlacesView: View {
    let api: API
    @State private var page = Loader<PlacesPage>()
    @State private var world = Loader<WorldPaths>()
    @State private var filter = PlacesFilter()
    @State private var showsCountries = false
    @State private var showsCities = false

    var body: some View {
        Loaded(loader: page, retry: load) { places in
            List {
                if let failure = page.failure ?? world.failure { StaleRow(failure: failure, retry: load) }
                map(places)
                counts(places)
                section("Countries", places.countries, showsAll: $showsCountries, name: \.name, count: \.count) { country in filter.people { $0.country = country.code } }
                section("Cities", places.cities, showsAll: $showsCities, name: \.label, count: \.count) { city in
                    filter.people { ($0.country, $0.city) = (city.country, city.code) }
                }
            }
            .onPaper()
            .pullToRefresh(load)
        }
        .navigationTitle("Places")
        .toolbar { ToolbarItem(placement: .topBarTrailing) { menu } }
        .task(id: filter) { await load() }
        .accessibilityIdentifier("places")
    }

    private var menu: some View {
        Menu {
            Picker("Closeness", selection: $filter.circle) {
                Text("Everybody").tag("")
                ForEach(Band.allCases) { Text(verbatim: $0.title).tag($0.rawValue) }
            }
            Picker("Role", selection: $filter.role) {
                Text("Any role").tag("")
                ForEach(RoleCode.allCases) { Text(verbatim: $0.title).tag($0.rawValue) }
            }
        } label: {
            Label("Filters", systemImage: filter == PlacesFilter() ? "line.3.horizontal.decrease.circle" : "line.3.horizontal.decrease.circle.fill")
        }
        .pickerStyle(.menu)
    }

    private func map(_ places: PlacesPage) -> some View {
        Section {
            NavigationLink(value: Route.worldMap(filter)) {
                Group {
                    if let world = world.value {
                        let drawing = WorldDrawing(world: world, places: places)
                        Canvas { context, size in
                            drawing.draw(context, Viewport(proportion: WorldMap.proportion, closest: 1), Viewport.Frame(width: size.width, height: size.height))
                        }
                    } else {
                        ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
                    }
                }
                .aspectRatio(WorldMap.proportion, contentMode: .fit)
                .accessibilityElement()
                .accessibilityLabel("Map of the world")
                .accessibilityHint("Opens it large. The lists below say the same in words.")
            }
            .accessibilityIdentifier("world")
        } footer: {
            Text("Drawn on this iPhone from outlines your computer keeps: no map service is asked. Cities: GeoNames (CC BY 4.0). Outlines: Natural Earth.")
        }
    }

    @ViewBuilder private func counts(_ places: PlacesPage) -> some View {
        Section {
            if places.likely > 0 {
                people(filter.people { $0.placeIs = "likely" }, String(localized: "Likely places")) {
                    LabeledContent("Only likely") { Text(places.likely, format: .number) }
                }
            }
            if places.unknown > 0 {
                people(filter.people { $0.country = "none" }, String(localized: "No known place")) {
                    LabeledContent("No known place") { Text(places.unknown, format: .number) }
                }
            }
        } header: {
            Text("\(places.placed) people with a known place")
        }
    }

    private func people(_ query: PeopleQuery, _ title: String, @ViewBuilder label: () -> some View) -> some View {
        NavigationLink(value: Route.people(query, title: title), label: label)
    }

    private func section<Place: Identifiable>(_ title: LocalizedStringKey, _ places: [Place], showsAll: Binding<Bool>, name: KeyPath<Place, String>, count: KeyPath<Place, Int>,
                                              query: @escaping (Place) -> PeopleQuery) -> some View {
        let limit = 8
        return Section(title) {
            ForEach(showsAll.wrappedValue ? places[...] : places.prefix(limit)) { place in
                people(query(place), place[keyPath: name]) {
                    LabeledContent { Text(place[keyPath: count], format: .number).monospacedDigit() } label: { Text(verbatim: place[keyPath: name]) }
                }
                .accessibilityIdentifier("place-row")
            }
            if places.count > limit, !showsAll.wrappedValue { Button("Show all \(places.count)") { withAnimation { showsAll.wrappedValue = true } } }
        }
    }

    private func load() async {
        async let counted: Void = page.load { [api, filter] in try await api.placesPage(circle: filter.circle, role: filter.role) }
        if world.value == nil { await world.load { [api] in WorldPaths(WorldMap(try await api.world())) } }
        await counted
    }
}

/// The map of the world on the whole screen, starting where the people are.
struct WorldMapView: View {
    let api: API
    let filter: PlacesFilter
    @State private var drawing = Loader<Both>()
    @State private var port = Viewport(proportion: WorldMap.proportion, closest: 30)
    @State private var picked: PlacesPage.City?

    struct Both: Sendable {
        let world: WorldPaths
        let places: PlacesPage
    }

    var body: some View {
        Loaded(loader: drawing, retry: load) { both in
            GeometryReader { place in
                let drawing = WorldDrawing(world: both.world, places: both.places, picked: picked)
                MapSurface(port: $port) { spot, frame in
                    withAnimation(.snappy) { picked = drawing.city(at: spot, port, frame) }
                } draw: {
                    drawing.draw($0, $1, $2)
                }
                .onAppear { show(both.places, in: place.size) }
                .accessibilityElement()
                .accessibilityLabel("Map of the world")
                .accessibilityHint("The screen before says the same in words.")
                .toolbar {
                    ToolbarItemGroup(placement: .topBarTrailing) {
                        Button("The whole world", systemImage: "globe") { port = Viewport(proportion: WorldMap.proportion, closest: 30) }
                        Button("Where people are", systemImage: "scope") { show(both.places, in: place.size) }
                    }
                }
            }
        }
        .overlay(alignment: .bottom) {
            if let city = picked {
                MapCard(route: .people(filter.people { ($0.country, $0.city) = (city.country, city.code) }, title: city.label)) {
                    withAnimation(.snappy) { picked = nil }
                } content: {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(verbatim: city.label).font(.headline)
                        Text("\(city.count) people").foregroundStyle(.secondary)
                        if city.likely > 0 { Text("\(city.likely) only likely").font(.footnote).foregroundStyle(.secondary) }
                    }
                }
            }
        }
        .background(Color.paper)
        .navigationTitle("Places")
        .navigationBarTitleDisplayMode(.inline)
        .task { if drawing.value == nil { await load() } }
        .accessibilityIdentifier("world-map")
    }

    /// The places with most of the people, so that one far away does not leave the others tiny.
    private func show(_ places: PlacesPage, in size: CGSize) {
        let all = places.cities.reduce(0) { $0 + $1.count }
        var (seen, main) = (0, [MapPoint]())
        for city in places.cities where seen * 10 < all * 7 {
            seen += city.count
            main.append(WorldMap.project(latitude: city.latitude, longitude: city.longitude))
        }
        port = port.showing(main, in: Viewport.Frame(width: size.width, height: size.height))
    }

    private func load() async {
        await drawing.load { [api, filter] in
            async let world = api.world()
            async let places = api.placesPage(circle: filter.circle, role: filter.role)
            return try await Both(world: WorldPaths(WorldMap(world)), places: places)
        }
    }
}
