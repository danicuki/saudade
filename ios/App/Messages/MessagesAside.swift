import SaudadeCore
import SwiftUI

/// The messages with somebody, for a line that leads to the person: a swipe or a long press opens them.
struct MessagesAside: Hashable {
    let query: MessagesQuery
    let title: String

    /// All of them, or the ones of a year.
    init(_ person: Someone, year: Int? = nil) {
        var query = MessagesQuery(person: person.uid)
        (query.from, query.to) = (year, year)
        self.query = query
        title = year.map { "\(Words.name(person.name)) · \(Words.plainYear($0))" } ?? Words.name(person.name)
    }
}

extension View {
    func offers(_ aside: MessagesAside, in opened: Binding<MessagesAside?>) -> some View {
        let button = Button { opened.wrappedValue = aside } label: { Label("Messages", systemImage: "bubble.left.and.bubble.right") }
        return swipeActions { button.tint(.accentColor) }.contextMenu { button }
    }

    /// Once in a screen, outside its list.
    func opens(_ aside: Binding<MessagesAside?>, _ api: API) -> some View {
        navigationDestination(item: aside) { MessagesList(api: api, query: $0.query, title: $0.title) }
    }
}
