import UIKit
import XCTest

/// Goes through every screen with the invented people and keeps a picture of each. The workflow runs
/// it on a small and a large phone and hands the pictures over (.github/workflows/ios.yml).
final class ScreensTests: XCTestCase {
    private var app: XCUIApplication!
    private var look = ""

    override func setUp() { continueAfterFailure = true }

    @MainActor func testLight() { tour("light", .light) }
    @MainActor func testDark() { tour("dark", .dark) }

    /// The same screens in Portuguese: a sentence left in English shows in the pictures.
    @MainActor func testPortuguese() {
        open("pt", .light, ["-AppleLanguages", "(pt)", "-AppleLocale", "pt_BR"])
        XCTAssertTrue(app.navigationBars["Início"].waitForExistence(timeout: 20))
        mainScreens()
    }

    /// The largest letters of the accessibility settings: nothing may be cut or overlap.
    @MainActor func testLargestLetters() {
        open("large-text", .light, ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"])
        mainScreens()
    }

    /// The system's own check of what VoiceOver says and of the size of what is tapped. A button
    /// without a name fails; the rest is printed in the log, to be looked at.
    @MainActor func testAccessibility() throws {
        open("audit", .light)
        XCTAssertTrue(screen("home").waitForExistence(timeout: 20))
        for (tab, name) in [(0, "home"), (1, "people"), (2, "ask"), (3, "messages"), (4, "more")] {
            app.tabBars.buttons.element(boundBy: tab).tap()
            _ = screen(name).waitForExistence(timeout: 10)
            try app.performAccessibilityAudit(for: [.sufficientElementDescription, .hitRegion, .elementDetection]) { issue in
                print("AUDIT \(name): \(issue.compactDescription) \(issue.element?.debugDescription.prefix(160) ?? "")")
                return issue.auditType != .sufficientElementDescription
            }
        }
    }

    // MARK: The tour

    @MainActor private func tour(_ look: String, _ appearance: XCUIDevice.Appearance) {
        open(look, appearance)
        mainScreens()

        // Home and what it opens. At its end, the last line must be free of the tab bar.
        app.tabBars.buttons.element(boundBy: 0).tap()
        for _ in 0..<5 { app.swipeUp() }
        let bands = app.buttons.matching(identifier: "band-row")
        let last = bands.element(boundBy: max(0, bands.count - 1))
        XCTAssertTrue(last.exists && last.isHittable, "\(look): the end of Home is under the tab bar")
        shot("01-home-3")
        if tapText("See the whole day") {
            shot("05-this-day", when: screen("this-day"))
            back()
        }
        if tapText("uncertain role") {
            shot("06-uncertain-roles", when: app.navigationBars["Uncertain roles"])
            back()
        }

        // The list, searched and filtered
        app.tabBars.buttons.element(boundBy: 1).tap()
        app.buttons["filters"].tap()
        shot("07-filters", when: app.buttons["show"])
        app.buttons["show"].tap()
        let search = app.searchFields.firstMatch
        if search.waitForExistence(timeout: 5) {
            search.tap()
            search.typeText("zzz")
            shot("08-nobody-found", when: app.staticTexts.containing(NSPredicate(format: "label CONTAINS 'zzz'")).firstMatch)
        } else {
            XCTFail("no search field")
        }

        // Ask: a list of people, then a question the model answers with messages, and a research
        app.tabBars.buttons.element(boundBy: 2).tap()
        if tapText("The emails of the 10") {
            shot("11-answer-people", when: app.staticTexts["Is this answer right?"])
            back()
        }
        ask("What did Jessica Elliott say about the cottage?")
        shot("11-answer", when: screen("citation"))
        screen("citation").tap()
        shot("11-passage", when: app.buttons["Open the conversation"])
        app.buttons["Done"].tap()
        if tapText("Research in depth") {
            shot("11-research", when: screen("citation"))
            back()
        }
        back()
        ask("Who knows about cake?")
        shot("11-answer-subject", when: screen("citation"))
        back()
        shot("11-ask-again", when: screen("asked-row"))
        if tapText("Answers you marked") {
            shot("11-marked", when: app.navigationBars["Answers you marked"])
            back()
        }
        if tapText("What the search covers") {
            shot("11-index", when: screen("search-index"))
            back()
        }

        // Review: a question of each kind. The examples keep no answer, so each is only looked at.
        app.tabBars.buttons.element(boundBy: 4).tap()
        if tapText("Review") {
            shot("12-review", when: screen("review"))
            for (line, name, mark) in [("The same person?", "pair", "yes"), ("Almost certain", "likely", "likely"), ("Who is this?", "who-is", "candidate"),
                                       ("Many with the same name", "same-name", "same-name"), ("Joined by the computer", "joined", "yes"), ("How are they related?", "relations", "relation-word")] {
                if tapText(line) {
                    shot("12-review-\(name)", when: screen(mark))
                    back()
                }
            }
            back()
        }

        // Circles: all of them, and one.
        if tapText("Circles") {
            shot("14-circles", when: screen("circles"))
            app.descendants(matching: .any).matching(identifier: "circle-row").firstMatch.tap()
            shot("14-circle", when: screen("circle"))
            app.swipeUp()
            shot("14-circle-2", when: screen("circle"))
            back()
            back()
        }

        // The maps: of closeness, with somebody found in it, and of the world.
        if tapText("Map") {
            shot("15-map", when: screen("closeness-map"))
            screen("closeness-map").tap()
            shot("15-map-tapped")
            back()
        }
        if tapText("Places") {
            shot("15-places", when: screen("places"))
            screen("world").tap()
            shot("15-world", when: screen("world-map"))
            screen("world-map").pinch(withScale: 2, velocity: 2)
            shot("15-world-near")
            back()
            app.swipeUp()
            shot("15-places-2", when: screen("place-row"))
            back()
        }

        // Companies: the list, and one.
        if tapText("Companies") {
            shot("17-companies", when: screen("company-row"))
            screen("company-row").tap()
            shot("17-company", when: screen("company"))
            back()
            back()
        }

        // Ties: the drawing. The words for it are on the page of each person, further down.
        if tapText("Ties") {
            shot("16-ties", when: screen("ties"))
            back()
        }

        // Lists: one with its people, who may belong, and the emails of nobody.
        if tapText("Lists") {
            shot("13-lists", when: screen("lists"))
            app.descendants(matching: .any).matching(identifier: "list-row").element(boundBy: 1).tap()
            shot("13-list", when: screen("list"))
            for (row, mark) in [("suggestions", "yes"), ("addresses", "aside")] {
                let line = app.descendants(matching: .any)[row].firstMatch
                if line.waitForExistence(timeout: 10) {
                    line.tap()
                    shot("13-list-\(row)", when: screen(mark))
                    back()
                }
            }
            back()
            back()
        }

        // The strongest ties of somebody, and the way from them to another person.
        app.tabBars.buttons.element(boundBy: 1).tap()
        row.tap()
        let ties = screen("person-ties-row")
        for _ in 0..<8 where !ties.isHittable { app.swipeUp() }
        ties.tap()
        shot("16-person-ties", when: screen("ties-you"))
        let way = screen("tie-path-from")
        for _ in 0..<8 where !way.isHittable { app.swipeUp() }
        way.tap()
        shot("16-tie-path", when: screen("other"))
        back()
        back()
        back()

        // Messages: an email conversation, and words found in a chat
        app.tabBars.buttons.element(boundBy: 3).tap()
        app.buttons["filters"].tap()
        shot("10-messages-filters", when: app.buttons["show"])
        app.buttons["show"].tap()
        if tapText("Cottage options") {
            shot("10-email", when: screen("conversation"))
            back()
        }
        app.swipeDown()
        if search.waitForExistence(timeout: 5) {
            search.tap()
            search.typeText("Sunday\n")
            screen("conversation-row").tap()
            shot("10-found", when: screen("found"))
            app.buttons["Next match"].tap()
            shot("10-found-next")
            back()
        }

        // Without a computer
        app.terminate()
        app.launch()
        XCTAssertTrue(screen("home").waitForExistence(timeout: 20))
        app.tabBars.buttons.element(boundBy: 4).tap()
        app.buttons["leave-examples"].tap()
        shot("09-welcome", when: app.buttons["examples"])
        app.buttons["examples"].tap()
        XCTAssertTrue(screen("home").waitForExistence(timeout: 20))
    }

    /// Home, the list, a person from top to bottom, the form and More.
    @MainActor private func mainScreens() {
        shot("01-home", when: screen("home"))
        app.swipeUp()
        shot("01-home-2")

        app.tabBars.buttons.element(boundBy: 1).tap()
        shot("02-people", when: row)

        row.tap()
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

        app.tabBars.buttons.element(boundBy: 2).tap()
        shot("11-ask", when: screen("question"))

        app.tabBars.buttons.element(boundBy: 3).tap()
        shot("10-messages", when: screen("conversation-row"))
        if tapText("Sunday") {
            shot("10-conversation", when: app.buttons["play"].firstMatch)
            app.swipeDown()
            shot("10-conversation-2")
            back()
        }

        app.tabBars.buttons.element(boundBy: 4).tap()
        shot("04-more", when: screen("more"))
    }

    // MARK: Hands and eyes

    @MainActor private func ask(_ question: String) {
        let field = screen("question")
        for _ in 0..<4 where !field.isHittable { app.swipeDown() }
        field.tap()
        field.typeText(question)
        app.buttons["send"].tap()
    }

    @MainActor private func open(_ look: String, _ appearance: XCUIDevice.Appearance, _ arguments: [String] = []) {
        self.look = look
        XCUIDevice.shared.appearance = appearance
        app = XCUIApplication()
        app.launchArguments = ["-demo"] + arguments
        app.launch()
        XCTAssertTrue(screen("home").waitForExistence(timeout: 20), "\(look): Home did not open")
        checkLook(appearance)
    }

    @MainActor private func screen(_ name: String) -> XCUIElement { app.descendants(matching: .any).matching(identifier: name).firstMatch }
    @MainActor private var row: XCUIElement { screen("person-row") }
    @MainActor private func back() { app.navigationBars.buttons.element(boundBy: 0).tap() }

    /// Taps a line by part of its text, going through the list to find it: down first, then up.
    @MainActor private func tapText(_ text: String) -> Bool {
        let line = app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", text)).firstMatch
        for turn in 0..<30 {
            if line.exists {
                if line.isHittable {
                    line.tap()
                    return true
                }
                scroll(down: line.frame.midY > app.frame.midY)
            } else {
                scroll(down: turn < 12)
            }
        }
        XCTFail("no “\(text)” on the screen")
        return false
    }

    /// Moves the list by a third of the screen and holds it there. A swipe would go on by itself, and
    /// on a small phone carry a line from under the tab bar to under the title without showing it.
    @MainActor private func scroll(down: Bool) {
        let (low, high) = (app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.7)), app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.37)))
        (down ? low : high).press(forDuration: 0.05, thenDragTo: down ? high : low, withVelocity: .default, thenHoldForDuration: 0.2)
    }

    /// The picture must have the look asked for: a dark page means the app follows the phone.
    @MainActor private func checkLook(_ appearance: XCUIDevice.Appearance) {
        guard let picture = XCUIScreen.main.screenshot().image.cgImage else { return XCTFail("no picture") }
        var dot: [UInt8] = [0, 0, 0, 0]   // the whole screen in one dot: its mean colour
        let space = CGColorSpaceCreateDeviceRGB()
        dot.withUnsafeMutableBytes { bytes in
            let context = CGContext(data: bytes.baseAddress, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4, space: space,
                                    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
            context?.interpolationQuality = .high
            context?.draw(picture, in: CGRect(x: 0, y: 0, width: 1, height: 1))
        }
        let light = (Int(dot[0]) + Int(dot[1]) + Int(dot[2])) / 3
        XCTAssertEqual(light < 110, appearance == .dark, "\(look): the screen has a mean light of \(light) of 255")
    }

    /// Keeps a picture, once what it must show is there.
    @MainActor private func shot(_ name: String, when element: XCUIElement? = nil) {
        if let element { XCTAssertTrue(element.waitForExistence(timeout: 20), "\(look): \(name) did not open") }
        let picture = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        picture.name = "\(look)_\(name)"
        picture.lifetime = .keepAlways
        add(picture)
    }
}
