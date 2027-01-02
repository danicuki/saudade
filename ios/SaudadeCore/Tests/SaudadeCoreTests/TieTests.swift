import Foundation
import Testing
@testable import SaudadeCore

@Suite("Ties and relations") struct TieTests {
    private let examples = Examples(folder: Files.contract).api

    private func graph(_ edges: String) throws -> TieGraph {
        let nodes = (1...6).map { #"{"uid": "p\#($0)", "name": "Person \#($0)"}"# }.joined(separator: ", ")
        return try JSONDecoder().decode(TieGraph.self, from: Data(#"{"built": true, "nodes": [\#(nodes)], "edges": [\#(edges)]}"#.utf8))
    }

    @Test func tiedPeopleAreDrawnNearer() throws {
        let edges = [(1, 2), (2, 3), (1, 3), (4, 5), (5, 6), (4, 6)].map { #"{"a": "p\#($0.0)", "b": "p\#($0.1)", "w": 1}"# }.joined(separator: ", ")
        let found = try graph(edges)
        let spots = found.layout()
        #expect(spots == found.layout() && spots.allSatisfy { (0...1).contains($0.x) && (0...1).contains($0.y) })
        func far(_ one: Int, _ other: Int) -> Double { hypot(spots[one].x - spots[other].x, spots[one].y - spots[other].y) }
        #expect([far(0, 1), far(1, 2), far(3, 4), far(4, 5)].max() ?? 1 < [far(0, 3), far(1, 4), far(2, 5)].min() ?? 0)
    }

    @Test func aGraphOfNobodyOrOneIsDrawn() throws {
        #expect(try JSONDecoder().decode(TieGraph.self, from: Data(#"{"built": false}"#.utf8)).layout().isEmpty)
        #expect(try JSONDecoder().decode(TieGraph.self, from: Data(#"{"nodes": [{"uid": "p1"}]}"#.utf8)).layout() == [MapPoint(x: 0.5, y: 0.5)])
        #expect(try graph(#"{"a": "p1", "b": "nobody", "w": 1}"#).layout().count == 6)
    }

    @Test func theExamplesHaveTiesAndAWayBetweenTwo() async throws {
        let found = try await examples.ties()
        #expect(found.isBuilt && found.nodes.count > 50 && found.edges.count > 50)
        let first = try await examples.ties(of: found.nodes[0].uid)
        #expect(first.isBuilt && !first.ties.isEmpty && first.owner != nil && first.ties[0].tie.strength == .veryStrong)
        let way = try await examples.tie(found.nodes[0].uid, first.ties[0].uid)
        #expect(way.isFound && way.direct != nil && way.links.count == way.chain.count - 1)
    }

    @Test func theGuessIsTheFirstAnswerWhenItSaysEnough() async throws {
        let page = try await examples.relationQuestions()
        #expect(page.items.count == page.total && page.choices.map(\.code) == ["familia", "outros", "nenhuma"])
        let item = try JSONDecoder().decode(RelationQuestion.self, from: Data(#"""
        {"a": {"uid": "p1"}, "b": {"uid": "p2"}, "relation": "colega", "label": "colleague", "ask_kin": false, "band": "talvez",
         "suggest": [{"relation": "amigos", "label": "friends"}, {"relation": "colega", "label": "colleague"}]}
        """#.utf8))
        #expect(item.answers.map(\.code) == ["colega", "amigos"])
        let family = try JSONDecoder().decode(RelationQuestion.self, from: Data(#"""
        {"a": {"uid": "p1"}, "b": {"uid": "p2"}, "relation": "familia", "label": "family", "ask_kin": true, "suggest": [{"relation": "pai", "label": "father"}]}
        """#.utf8))
        #expect(family.answers.map(\.code) == ["pai"])
    }

    /// The owner's own kinship goes to another place than the one of two other people.
    @Test func theOwnersKinshipIsSaidOfThePerson() async throws {
        let transport = FakeTransport { _, _, _ in json("{}") }
        let api = API(pauses: []) { try await transport.send($0, to: home, token: nil, language: "en") }
        for me in ["true", "false"] {
            let item = try JSONDecoder().decode(RelationQuestion.self, from: Data(#"{"a": {"uid": "p1", "me": \#(me)}, "b": {"uid": "p2"}}"#.utf8))
            try await api.setRelation(item, "pai")
        }
        #expect(transport.asked.map { $0.split(separator: " ").last ?? "" } == ["/api/person/p2/parentesco", "/api/relations"])
    }
}
