import UIKit
import XCTest

/// Hands and eyes to go through the app with the invented people, keeping a picture of each screen.
/// Every test starts the app again: what fails in one screen does not hide the next ones.
class Walk: XCTestCase {
    var app: XCUIApplication!

    /// The name of these pictures, and how the app starts for them.
    class var look: String { "light" }
    class var arguments: [String] { [] }
    private var look: String { Self.look }

    override func setUp() { continueAfterFailure = true }

    @MainActor func open() {
        app = XCUIApplication()
        app.terminate()     // one that froze in the test before would make everything wait for it
        let appearance: XCUIDevice.Appearance = look == "dark" ? .dark : .light
        XCUIDevice.shared.appearance = appearance
        app.launchArguments = ["-demo"] + Self.arguments
        app.launch()
        XCTAssertTrue(screen("home").waitForExistence(timeout: 20), "\(look): Home did not open")
        checkLook(appearance)
    }

    /// Opens the app at one of its tabs.
    @MainActor func open(tab: Int) {
        open()
        app.tabBars.buttons.element(boundBy: tab).tap()
    }

    // MARK: Hands

    @MainActor func back() { app.navigationBars.buttons.element(boundBy: 0).tap() }

    /// Opens a line, keeps the picture of what it leads to, and comes back.
    @MainActor func visit(_ line: String, _ name: String, when element: XCUIElement) {
        guard tapText(line) else { return }
        shot(name, when: element)
        back()
    }

    /// Taps a line by part of its text, going through the list to find it: down first, then up.
    @MainActor func tapText(_ text: String) -> Bool {
        let line = element(saying: text)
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
        XCTFail("\(look): no “\(text)” on the screen")
        return false
    }

    /// Moves the list by a third of the screen and holds it there. A swipe would go on by itself, and
    /// on a small phone carry a line from under the tab bar to under the title without showing it.
    @MainActor private func scroll(down: Bool) {
        let (low, high) = (app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.7)), app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.37)))
        (down ? low : high).press(forDuration: 0.05, thenDragTo: down ? high : low, withVelocity: .default, thenHoldForDuration: 0.2)
    }

    /// Moves something and says so when the app does not answer after it. An app that is never still
    /// makes the tests wait for a minute at each step, and is frozen in the hand.
    @MainActor func steady(_ what: String, _ move: () -> Void) {
        let start = Date()
        move()
        XCTAssertLessThan(Date().timeIntervalSince(start), 30, "\(look): \(what) froze the app")
    }

    // MARK: Eyes

    @MainActor func screen(_ name: String) -> XCUIElement { app.descendants(matching: .any).matching(identifier: name).firstMatch }
    @MainActor func element(saying text: String) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", text)).firstMatch
    }

    /// Keeps a picture, once what it must show is there.
    @MainActor func shot(_ name: String, when element: XCUIElement? = nil) {
        if let element { XCTAssertTrue(element.waitForExistence(timeout: 20), "\(look): \(name) did not open") }
        let picture = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        picture.name = "\(look)_\(name)"
        picture.lifetime = .keepAlways
        add(picture)
    }

    /// The picture must have the look asked for: a dark page means the app follows the phone.
    @MainActor private func checkLook(_ appearance: XCUIDevice.Appearance) {
        guard let picture = XCUIScreen.main.screenshot().image.cgImage else { return XCTFail("no picture") }
        var dot: [UInt8] = [0, 0, 0, 0]     // the whole screen in one dot: its mean colour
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
}
