import XCTest

/// Fixture-mode (FixturePlayerState) checks for the Apple Music-style player.
final class NativeNowPlayingInterfaceTests: XCTestCase {
    override func setUpWithError() throws { continueAfterFailure = false }

    @MainActor func testMiniPlayerExpandsCollapsesAndOpensLyrics() throws {
        let app = launch(screen: "miniplayer")
        let mini = app.buttons["nativeMiniPlayer"]
        XCTAssertTrue(mini.waitForExistence(timeout: 10))
        XCTAssertFalse(app.buttons["nativePlayerToggle"].exists, "Now Playing starts collapsed")
        XCTAssertTrue(app.tabBars.buttons["Музыка"].isHittable, "The mini player must sit above the tab bar")
        capture(app, "NowPlaying-Mini")

        mini.tap()
        XCTAssertTrue(app.buttons["nativePlayerToggle"].waitForExistence(timeout: 5))
        waitForDisappearance(app.buttons["nativeMiniPlayer"])
        XCTAssertTrue(app.buttons["nowPlayingCollapse"].exists)
        XCTAssertFalse(app.buttons["miniPlayerPlayPause"].exists, "Mini controls are hidden at once, never shown with the card's")
        capture(app, "NowPlaying-Expanded")

        let lyrics = app.buttons["nativePlayerLyrics"]
        XCTAssertTrue(lyrics.waitForExistence(timeout: 5))
        lyrics.tap()
        XCTAssertTrue(app.buttons["lyric-line-2"].waitForExistence(timeout: 5), "Fixture lyrics must render as tappable lines")
        XCTAssertTrue(app.buttons["nativePlayerToggle"].exists, "Transport stays available in lyrics mode")
        XCTAssertEqual(app.buttons.matching(identifier: "nativePlayerToggle").count, 1, "One transport, moved, not a crossfaded copy")
        XCTAssertEqual(app.buttons.matching(identifier: "nativePlayerLyrics").count, 1)
        XCTAssertEqual(app.descendants(matching: .any).matching(identifier: "nowPlayingArtwork").count, 1,
                       "The same artwork shrinks into the lyrics header")
        capture(app, "NowPlaying-Lyrics")

        app.buttons["nowPlayingCollapse"].tap()
        XCTAssertTrue(app.buttons["nativeMiniPlayer"].waitForExistence(timeout: 5))
        waitForDisappearance(app.buttons["nativePlayerToggle"])
        XCTAssertEqual(app.webViews.count, 0)
    }

    @MainActor func testSwipeDownCanBeCancelledOrDismissesAndPlayPauseToggles() throws {
        let app = launch(screen: "nowplaying")
        let toggle = app.buttons["nativePlayerToggle"]
        XCTAssertTrue(toggle.waitForExistence(timeout: 10))
        XCTAssertEqual(toggle.label, "Пауза", "Fixture starts playing")
        toggle.tap()
        let paused = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label == %@", "Слушать"), object: toggle)
        XCTAssertEqual(XCTWaiter.wait(for: [paused], timeout: 3), .completed, "Play/pause toggles the fixture")
        XCTAssertFalse(app.buttons["nativeMiniPlayer"].exists, "Mini player never shows on top of Now Playing")
        // Start on the header label: a non-button area that always starts a dismiss.
        let header = app.staticTexts["Тестовый плеер"]
        XCTAssertTrue(header.waitForExistence(timeout: 3))
        let start = header.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        // Short drag, held still before release: springs back.
        start.press(forDuration: 0.1, thenDragTo: start.withOffset(CGVector(dx: 0, dy: 90)), withVelocity: .slow, thenHoldForDuration: 0.4)
        XCTAssertTrue(app.buttons["nowPlayingCollapse"].waitForExistence(timeout: 3))
        XCTAssertFalse(app.buttons["nativeMiniPlayer"].exists, "A cancelled swipe keeps Now Playing open")
        // Long, fast drag: collapses to the mini player.
        start.press(forDuration: 0.05, thenDragTo: start.withOffset(CGVector(dx: 0, dy: 460)), withVelocity: .fast, thenHoldForDuration: 0)
        XCTAssertTrue(app.buttons["nativeMiniPlayer"].waitForExistence(timeout: 5), "Swipe down collapses Now Playing")
        waitForDisappearance(app.buttons["nowPlayingCollapse"])
    }

    @MainActor func testLyricsScreenHighlightsAndSeeks() throws {
        let app = launch(screen: "lyrics")
        let toggle = app.buttons["nativePlayerToggle"]
        XCTAssertTrue(toggle.waitForExistence(timeout: 15))
        // Freeze the fixture at its current position before choosing a line:
        // a slow runner cannot satisfy the assertion by advancing the clock.
        toggle.tap()
        let paused = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label == %@", "Слушать"), object: toggle)
        XCTAssertEqual(XCTWaiter.wait(for: [paused], timeout: 5), .completed)
        let current = NSPredicate(format: "value == %@", "Текущая строка")
        let active = app.buttons.matching(current).firstMatch
        XCTAssertTrue(active.waitForExistence(timeout: 5), "One line is highlighted in sync with the fixture clock")
        let start = try XCTUnwrap(Int(active.identifier.dropFirst("lyric-line-".count)))
        let line = app.buttons["lyric-line-\(start + 1)"]
        XCTAssertTrue(line.waitForExistence(timeout: 5) && line.isHittable)
        XCTAssertNotEqual(line.value as? String, "Текущая строка")
        line.tap()
        let selected = XCTNSPredicateExpectation(predicate: current, object: line)
        XCTAssertEqual(XCTWaiter.wait(for: [selected], timeout: 5), .completed, "Tapping a line seeks to it")
        XCTAssertEqual(app.buttons.matching(current).count, 1)
        XCTAssertEqual(toggle.label, "Слушать", "Seek must preserve pause")
        capture(app, "NowPlaying-Lyrics-Seek")
    }

    @MainActor func testCloseImmediatelyReleasesTabsAndRepeatedOpenDoesNotChangePlayback() throws {
        let app = launch(screen: "nowplaying")
        let toggle = app.buttons["nativePlayerToggle"]
        XCTAssertTrue(toggle.waitForExistence(timeout: 10))
        toggle.tap()
        for _ in 0..<3 {
            XCTAssertEqual(toggle.label, "Слушать")
            app.buttons["nowPlayingCollapse"].tap()
            // No sleep or wait for the closing card before navigating the underlying screen.
            app.tabBars.buttons["Главная"].tap()
            XCTAssertTrue(app.staticTexts["Тестовый XASS"].waitForExistence(timeout: 3))
            let mini = app.buttons["nativeMiniPlayer"]
            XCTAssertTrue(mini.waitForExistence(timeout: 3))
            let play = app.buttons["miniPlayerPlayPause"]
            XCTAssertTrue(play.isHittable)
            XCTAssertLessThanOrEqual(play.frame.maxY, app.tabBars.firstMatch.frame.minY,
                                     "Mini player must not intercept tab bar taps")
            XCTAssertFalse(toggle.exists)
            mini.doubleTap()
            XCTAssertTrue(toggle.waitForExistence(timeout: 3))
            XCTAssertEqual(toggle.label, "Слушать", "A repeated expand tap must not activate the incoming transport")
            XCTAssertEqual(app.buttons.matching(identifier: "nativePlayerToggle").count, 1)
        }
        capture(app, "NowPlaying-Repeated-Reopen")
    }

    @MainActor func testReducedMotionCloseAndReopenKeepsSinglePlayer() throws {
        let app = launch(screen: "nowplaying", reducedMotion: true)
        XCTAssertTrue(app.buttons["nativePlayerToggle"].waitForExistence(timeout: 10))
        app.buttons["nowPlayingCollapse"].tap()
        app.tabBars.buttons["Музыка"].tap()
        XCTAssertTrue(app.buttons["nativeMiniPlayer"].waitForExistence(timeout: 3))
        XCTAssertFalse(app.buttons["nativePlayerToggle"].exists)
        app.buttons["nativeMiniPlayer"].tap()
        XCTAssertTrue(app.buttons["nativePlayerToggle"].waitForExistence(timeout: 3))
        XCTAssertEqual(app.buttons["nativePlayerToggle"].label, "Пауза")
        XCTAssertFalse(app.buttons["miniPlayerPlayPause"].exists)
        capture(app, "NowPlaying-ReducedMotion-Reopen")
    }

    @MainActor func testLyricsToolsHaveOneEntryAndCloseBackAndReopenKeepPlayer() throws {
        let app = launch(screen: "lyrics")
        let tools = app.buttons["nowPlayingLyricsTools"]
        XCTAssertTrue(tools.waitForExistence(timeout: 10))
        app.buttons["nowPlayingLyricsLanguage"].tap()
        XCTAssertTrue(app.buttons["lyricsTranslationToggle"].waitForExistence(timeout: 3))
        XCTAssertTrue(app.buttons["lyricsPronunciationToggle"].exists)
        let duplicateTextAction = NSPredicate(format: "label == %@ AND identifier != %@",
                                             "Найти текст или расшифровать", "nowPlayingLyricsTools")
        XCTAssertEqual(app.buttons.matching(duplicateTextAction).count, 0, "Language menu contains only distinct language actions")
        // The screen centre lies inside the language menu's disabled hint row.
        // Tap outside the popup and verify dismissal before using the player.
        app.coordinate(withNormalizedOffset: CGVector(dx: 0.95, dy: 0.2)).tap()
        waitForDisappearance(app.buttons["lyricsTranslationToggle"])
        XCTAssertTrue(tools.isHittable)
        tools.tap()
        XCTAssertTrue(app.buttons["phoneTranscriptionDisclosure"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["lyricsToolsDone"].exists)
        XCTAssertFalse(app.buttons["nativeTrackInformation"].exists, "Lyrics opens the text tools directly, not another actions menu")
        app.buttons["lyricsToolsDone"].tap()
        XCTAssertTrue(tools.waitForExistence(timeout: 3))
        tools.tap()
        XCTAssertTrue(app.buttons["lyricsToolsDone"].waitForExistence(timeout: 3))
        app.buttons["lyricsToolsDone"].tap()
        app.buttons["nativePlayerMore"].tap()
        let actions = app.collectionViews["nativeTrackActionsList"]
        XCTAssertTrue(actions.waitForExistence(timeout: 3))
        XCTAssertFalse(app.buttons["nativeTrackPCTranscription"].exists)
        let informationEntry = app.buttons["nativeTrackInformation"]
        // A medium sheet materializes this row below the bottom edge. Its
        // existence does not mean tap() can reach it; scroll the sheet's List,
        // not the lyrics view behind it, until the complete row is visible.
        for _ in 0..<5 {
            if fullyVisible(informationEntry, in: actions, app: app) { break }
            actions.swipeUp()
        }
        XCTAssertTrue(fullyVisible(informationEntry, in: actions, app: app), "Information row is reachable inside the actions sheet")
        informationEntry.tap()
        let informationBar = app.navigationBars["Информация о песне"]
        XCTAssertTrue(informationBar.waitForExistence(timeout: 3))
        let information = app.collectionViews["nativeEnrichment"]
        XCTAssertTrue(information.waitForExistence(timeout: 3))
        let phoneTranscription = app.buttons["phoneTranscriptionDisclosure"]
        // More opens a medium-height sheet. Form materializes rows as they
        // enter the viewport; reach the phone tools through a real scroll.
        for _ in 0..<5 {
            if phoneTranscription.exists && phoneTranscription.isHittable { break }
            information.swipeUp()
        }
        XCTAssertTrue(phoneTranscription.exists && phoneTranscription.isHittable)
        informationBar.buttons.firstMatch.tap()
        XCTAssertTrue(app.buttons["nativeTrackInformation"].waitForExistence(timeout: 3))
        app.buttons["Готово"].tap()
        XCTAssertTrue(app.buttons["nativePlayerToggle"].waitForExistence(timeout: 3))
        capture(app, "NowPlaying-TextTools-Returned")
    }

    @MainActor private func launch(screen: String, reducedMotion: Bool = false) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["--native-ui-fixture", "--native-ui-screen", screen]
        if reducedMotion { app.launchArguments.append("--native-ui-reduce-motion") }
        app.launch()
        return app
    }

    @MainActor private func waitForDisappearance(_ element: XCUIElement) {
        let removed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: element)
        XCTAssertEqual(XCTWaiter.wait(for: [removed], timeout: 5), .completed)
    }

    @MainActor private func fullyVisible(_ element: XCUIElement, in container: XCUIElement, app: XCUIApplication) -> Bool {
        guard element.exists, element.isHittable, element.frame.height > 0 else { return false }
        let viewport = container.frame.intersection(app.frame).insetBy(dx: 0, dy: 24)
        return viewport.contains(element.frame)
    }

    @MainActor private func capture(_ app: XCUIApplication, _ name: String) {
        let attachment = XCTAttachment(screenshot: app.screenshot())
        attachment.name = name; attachment.lifetime = .keepAlways; add(attachment)
    }
}
