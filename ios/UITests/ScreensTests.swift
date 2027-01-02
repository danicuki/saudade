import XCTest

/// The screens everybody meets first. The classes below walk through them in their own look.
class FirstScreens: Walk {
    /// Only the looks run, not this class by itself.
    override class var defaultTestSuite: XCTestSuite { self == FirstScreens.self ? XCTestSuite(name: "FirstScreens") : super.defaultTestSuite }

    @MainActor func testHome() {
        open()
        shot("01-home", when: screen("home"))
        app.swipeUp()
        shot("01-home-2")
    }

    /// A person from top to bottom, and the form.
    @MainActor func testPeople() {
        open(tab: 1)
        shot("02-people", when: screen("person-row"))
        screen("person-row").tap()
        shot("03-person", when: screen("person"))
        app.buttons["edit"].tap()
        shot("03-person-edit", when: app.textFields["name"])
        app.navigationBars.buttons.element(boundBy: 0).tap()
        XCTAssertTrue(app.textFields["name"].waitForNonExistence(timeout: 5))
        for part in 2...6 {
            app.swipeUp()
            shot("03-person-\(part)")
        }
        back()
    }

    /// A conversation opens at its last message, whole and free of the tab bar, with the same margin
    /// on both sides. It is read up to its start and back to the end.
    @MainActor func testMessages() {
        open(tab: 3)
        shot("10-messages", when: screen("conversation-row"))
        guard tapText("Sunday") else { return }
        shot("10-conversation", when: screen("conversation"))
        let (theirs, last) = (element(saying: "the kettle will be on"), element(saying: "wait to see everyone"))
        XCTAssertTrue(theirs.exists && last.exists, "\(Self.look): the conversation has no last messages")
        XCTAssertLessThanOrEqual(last.frame.maxY, app.tabBars.firstMatch.frame.minY + 1, "\(Self.look): the last message is under the tab bar")
        XCTAssertEqual(theirs.frame.minX, app.frame.width - last.frame.maxX, accuracy: 1, "\(Self.look): the margins are not the same")

        // A voice message with its sound is further up.
        let play = app.buttons["play"].firstMatch
        for _ in 0..<12 where !play.isHittable { steady("reading a conversation") { app.swipeDown() } }
        XCTAssertTrue(play.isHittable, "\(Self.look): no voice message to play")
        shot("10-conversation-2")
        for _ in 0..<8 { steady("going up a conversation") { app.swipeDown() } }
        shot("10-conversation-3")
        for _ in 0..<8 { steady("going down a conversation") { app.swipeUp() } }
        back()
        XCTAssertTrue(screen("conversation-row").waitForExistence(timeout: 10), "\(Self.look): the conversation did not close")
    }

    @MainActor func testAskAndMore() {
        open(tab: 2)
        shot("11-ask", when: screen("question"))
        app.tabBars.buttons.element(boundBy: 4).tap()
        shot("04-more", when: screen("more"))
    }
}

/// The same screens in Portuguese: a sentence left in English shows in the pictures.
final class PortugueseTests: FirstScreens {
    override class var look: String { "pt" }
    override class var arguments: [String] { ["-AppleLanguages", "(pt)", "-AppleLocale", "pt_BR"] }

    @MainActor func testItSpeaksPortuguese() {
        open()
        XCTAssertTrue(app.navigationBars["Início"].waitForExistence(timeout: 20))
    }
}

/// The largest letters of the accessibility settings: nothing may be cut or overlap.
final class LargestLettersTests: FirstScreens {
    override class var look: String { "large-text" }
    override class var arguments: [String] { ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"] }
}

/// The system's own check of what VoiceOver says and of the size of what is tapped. A button
/// without a name fails; the rest is printed in the log, to be looked at.
final class AccessibilityTests: Walk {
    override class var look: String { "audit" }

    @MainActor func testEveryTab() throws {
        open()
        for (tab, name) in [(0, "home"), (1, "people"), (2, "ask"), (3, "messages"), (4, "more")] {
            app.tabBars.buttons.element(boundBy: tab).tap()
            _ = screen(name).waitForExistence(timeout: 10)
            try app.performAccessibilityAudit(for: [.sufficientElementDescription, .hitRegion, .elementDetection]) { issue in
                print("AUDIT \(name): \(issue.compactDescription) \(issue.element?.debugDescription.prefix(160) ?? "")")
                return issue.auditType != .sufficientElementDescription
            }
        }
    }
}

/// Every screen of the app. The workflow runs it on a small and a large phone, light and dark, and
/// hands the pictures over (.github/workflows/ios.yml).
final class ScreensTests: FirstScreens {
    override class var look: String { ProcessInfo.processInfo.environment["SAUDADE_LOOK"] ?? "light" }

    /// Home and what it opens. At its end, the last line must be free of the tab bar.
    @MainActor func testWhatHomeOpens() {
        open()
        for _ in 0..<5 { app.swipeUp() }
        let bands = app.buttons.matching(identifier: "band-row")
        let last = bands.element(boundBy: max(0, bands.count - 1))
        XCTAssertTrue(last.exists && last.isHittable, "\(Self.look): the end of Home is under the tab bar")
        shot("01-home-3")
        visit("See the whole day", "05-this-day", when: screen("this-day"))
        visit("uncertain role", "06-uncertain-roles", when: app.navigationBars["Uncertain roles"])
    }

    /// The list of people, filtered and searched.
    @MainActor func testSearchingPeople() {
        open(tab: 1)
        app.buttons["filters"].tap()
        shot("07-filters", when: app.buttons["show"])
        app.buttons["show"].tap()
        let search = app.searchFields.firstMatch
        XCTAssertTrue(search.waitForExistence(timeout: 5), "\(Self.look): no search field")
        search.tap()
        search.typeText("zzz")
        shot("08-nobody-found", when: app.staticTexts.containing(NSPredicate(format: "label CONTAINS 'zzz'")).firstMatch)
    }

    /// A list of people, questions the model answers with messages, and a research.
    @MainActor func testAnswers() {
        open(tab: 2)
        visit("The emails of the 10", "11-answer-people", when: app.staticTexts["Is this answer right?"])
        ask("What did Jessica Elliott say about the cottage?")
        shot("11-answer", when: screen("citation"))
        screen("citation").tap()
        shot("11-passage", when: app.buttons["Open the conversation"])
        app.buttons["Done"].tap()
        visit("Research in depth", "11-research", when: screen("citation"))
        back()
        ask("Who knows about cake?")
        shot("11-answer-subject", when: screen("citation"))
        back()
        shot("11-ask-again", when: screen("asked-row"))
        visit("Answers you marked", "11-marked", when: app.navigationBars["Answers you marked"])
        visit("What the search covers", "11-index", when: screen("search-index"))
    }

    /// A question of each kind. The examples keep no answer, so each is only looked at.
    @MainActor func testReview() {
        open(tab: 4)
        guard tapText("Review") else { return }
        shot("12-review", when: screen("review"))
        for (line, name, mark) in [("The same person?", "pair", "yes"), ("Almost certain", "likely", "likely"), ("Who is this?", "who-is", "candidate"),
                                   ("Many with the same name", "same-name", "same-name"), ("Joined by the computer", "joined", "yes"),
                                   ("How are they related?", "relations", "relation-word")] {
            visit(line, "12-review-\(name)", when: screen(mark))
        }
    }

    /// All the circles, and one.
    @MainActor func testCircles() {
        open(tab: 4)
        guard tapText("Circles") else { return }
        shot("14-circles", when: screen("circles"))
        screen("circle-row").tap()
        shot("14-circle", when: screen("circle"))
        app.swipeUp()
        shot("14-circle-2", when: screen("circle"))
        guard tapText("Email addresses") else { return }
        shot("14-circle-emails", when: screen("circle-emails-list"))
    }

    /// The map of closeness, touched in its middle.
    @MainActor func testMap() {
        open(tab: 4)
        guard tapText("Map") else { return }
        shot("15-map", when: screen("closeness-map"))
        screen("closeness-map").tap()
        shot("15-map-tapped")
    }

    @MainActor func testPlaces() {
        open(tab: 4)
        guard tapText("Places") else { return }
        shot("15-places", when: screen("places"))
        screen("world").tap()
        shot("15-world", when: screen("world-map"))
        screen("world-map").pinch(withScale: 2, velocity: 2)
        shot("15-world-near")
        back()
        app.swipeUp()
        shot("15-places-2", when: screen("place-row"))
    }

    @MainActor func testCompanies() {
        open(tab: 4)
        guard tapText("Companies") else { return }
        shot("17-companies", when: screen("company-row"))
        screen("company-row").tap()
        shot("17-company", when: screen("company"))
    }

    /// The drawing, the strongest ties of somebody, and the way from them to another person.
    @MainActor func testTies() {
        open(tab: 4)
        visit("Ties", "16-ties", when: screen("ties"))
        app.tabBars.buttons.element(boundBy: 1).tap()
        screen("person-row").tap()
        guard tapText("Strongest ties") else { return }
        shot("16-person-ties", when: screen("ties-you"))
        guard tapText("How are they tied to somebody else?") else { return }
        shot("16-tie-path", when: screen("other"))
    }

    /// A list with its people, who may belong, and the emails of nobody.
    @MainActor func testLists() {
        open(tab: 4)
        guard tapText("Lists") else { return }
        shot("13-lists", when: screen("lists"))
        app.descendants(matching: .any).matching(identifier: "list-row").element(boundBy: 1).tap()
        shot("13-list", when: screen("list"))
        visit("Who may belong", "13-list-suggestions", when: screen("yes"))
        visit("Emails of nobody here", "13-list-addresses", when: screen("aside"))
    }

    /// What is new since the last visit, and in a longer time.
    @MainActor func testNews() {
        open()
        app.buttons["whats-new"].tap()
        shot("19-news", when: screen("new-person"))
        app.buttons["90 days"].tap()
        app.swipeUp()
        shot("19-news-2", when: element(saying: "messages"))
    }

    /// The whole life, and one year of it with its days.
    @MainActor func testRewind() {
        open(tab: 4)
        guard tapText("Rewind") else { return }
        shot("21-rewind", when: element(saying: "Who marked each time"))
        guard tapText("Year by year") else { return }
        screen("life-year").tap()
        shot("21-rewind-this-year", when: screen("year-before"))
        screen("year-before").tap()
        shot("21-rewind-year", when: element(saying: "Day by day"))
        app.swipeUp()
        shot("21-rewind-people")
    }

    /// The subjects, one of them, and the editor of one preference. Nothing is changed.
    @MainActor func testPreferences() {
        open(tab: 4)
        guard tapText("Preferences") else { return }
        shot("22-preferences", when: screen("preference-group"))
        screen("preference-group").tap()
        shot("22-preferences-you", when: screen("preferences-of-a-group"))
        guard tapText("Languages in your archive") else { return }
        shot("22-preference", when: app.buttons["Save"])
        back()
        back()
        guard tapText("Online lookups") else { return }
        // The switch is at the end of its line, and the element is the whole line.
        app.switches.firstMatch.coordinate(withNormalizedOffset: CGVector(dx: 0.93, dy: 0.5)).tap()
        shot("22-preference-online", when: app.buttons["Turn on"])
    }

    /// What can be said about who a page is. The questions are opened and left, and nothing is saved.
    @MainActor func testWhoIsWho() {
        open(tab: 1)
        XCTAssertTrue(screen("person-row").waitForExistence(timeout: 20))
        screen("person-row").tap()
        guard tapText("Addresses, groups and networks") else { return }
        shot("23-details", when: screen("details"))
        guard tapText("Join with another page") else { return }
        XCTAssertTrue(screen("people-picker").waitForExistence(timeout: 20))
        app.descendants(matching: .any).matching(identifier: "pick").element(boundBy: 1).tap()
        shot("23-join", when: app.buttons["join-them"])
        app.buttons["Cancel"].tap()
        app.buttons["Done"].tap()
        guard tapText("Separate addresses") else { return }
        screen("separate-address").tap()
        shot("23-separate", when: app.buttons["separate-them"])
        app.buttons["separate-them"].tap()
        XCTAssertTrue(app.alerts.firstMatch.waitForExistence(timeout: 5))
        shot("23-separate-question")
        app.alerts.buttons["Cancel"].tap()
        app.navigationBars.buttons["Cancel"].tap()
        guard tapText("This is me") else { return }
        XCTAssertTrue(app.alerts.firstMatch.waitForExistence(timeout: 5))
        shot("23-this-is-me")
        app.alerts.buttons["Cancel"].tap()
        guard tapText("Add an email address") else { return }
        shot("23-add-email", when: app.textFields["new-email"])
    }

    /// How often it was right, what was written about the screens, and the form of a new comment.
    @MainActor func testQualityAndComments() {
        open(tab: 4)
        guard tapText("Review"), tapText("How often it was right") else { return }
        shot("24-quality", when: element(saying: "What you marked"))
        guard tapText("Your comments") else { return }
        shot("24-comments", when: screen("comment"))
        app.buttons["write-comment"].tap()
        shot("24-comment", when: screen("comment-text"))
    }

    /// The archives, one of them, and what an update would do. It is not started.
    @MainActor func testSources() {
        open(tab: 4)
        guard tapText("Sources") else { return }
        shot("20-sources", when: screen("update-everything"))
        app.buttons["update-everything"].tap()
        shot("20-sources-update", when: element(saying: "safety copy"))
        app.buttons["Cancel"].tap()
        screen("source").tap()
        shot("20-source", when: element(saying: "Conversations"))
    }

    /// The campaigns, the people of one, a message, and the form of a new one.
    @MainActor func testCampaigns() {
        open(tab: 4)
        guard tapText("Campaigns") else { return }
        shot("18-campaigns", when: screen("campaign-row"))
        guard tapText("writing letters") else { return }
        shot("18-campaign", when: screen("group-row"))
        screen("group-row").tap()
        shot("18-campaign-group", when: screen("draft"))
        back()
        app.swipeUp()
        shot("18-campaign-2", when: screen("recipient-row"))
        screen("recipient-row").tap()
        shot("18-campaign-message", when: screen("open-message"))
        app.swipeUp()
        screen("skip").tap()
        shot("18-campaign-skip", when: app.buttons["No reason"])
    }

    @MainActor func testNewCampaign() {
        open(tab: 4)
        guard tapText("Campaigns") else { return }
        XCTAssertTrue(screen("campaign-row").waitForExistence(timeout: 20))
        app.buttons["new-campaign"].tap()
        app.buttons["Show something I made"].tap()
        shot("18-new-campaign", when: app.textFields["campaign-title"])
    }

    /// The filters of the messages, an email conversation, and words found in a chat.
    @MainActor func testFindingMessages() {
        open(tab: 3)
        app.buttons["filters"].tap()
        shot("10-messages-filters", when: app.buttons["show"])
        app.buttons["show"].tap()
        visit("Cottage options", "10-email", when: screen("conversation"))
        app.swipeDown()
        let search = app.searchFields.firstMatch
        XCTAssertTrue(search.waitForExistence(timeout: 5), "\(Self.look): no search field")
        search.tap()
        search.typeText("Sunday\n")
        screen("conversation-row").tap()
        shot("10-found", when: screen("found"))
        app.buttons["Next match"].tap()
        shot("10-found-next")
    }

    /// Without a computer and without the examples.
    @MainActor func testWelcome() {
        open(tab: 4)
        app.buttons["leave-examples"].tap()
        shot("09-welcome", when: app.buttons["examples"])
        app.buttons["examples"].tap()
        XCTAssertTrue(screen("home").waitForExistence(timeout: 20))
    }

    @MainActor private func ask(_ question: String) {
        let field = screen("question")
        for _ in 0..<4 where !field.isHittable { app.swipeDown() }
        field.tap()
        field.typeText(question)
        app.buttons["send"].tap()
    }
}
