import XCTest

final class NativeInterfaceTests: XCTestCase {
    override func setUpWithError() throws {
        continueAfterFailure = false
    }

    @MainActor func testAllPrimaryTabsRemainReachableWithMiniPlayer() throws {
        let app = launch(screen: "home")
        for title in ["Главная", "Музыка", "Сайт", "Инструменты", "Погода", "Главная"] {
            selectTab(title, in: app)
            switch title {
            case "Главная": XCTAssertTrue(app.staticTexts["Тестовый XASS"].waitForExistence(timeout: 5))
            case "Музыка": XCTAssertTrue(app.buttons["track-1"].waitForExistence(timeout: 5))
            case "Сайт": XCTAssertTrue(app.buttons["nativeEditSiteProfile"].waitForExistence(timeout: 5))
            case "Инструменты": XCTAssertTrue(app.buttons["nativeToolsDevices"].waitForExistence(timeout: 5))
            case "Погода": XCTAssertTrue(app.staticTexts["Москва"].waitForExistence(timeout: 5))
            default: XCTFail("Unknown tab")
            }
            XCTAssertEqual(app.webViews.count, 0, "\(title) must be rendered by the native interface")
            capture(app, "Native-Tab-\(title)")
        }
    }

    @MainActor func testExchangeIsNativeAndNeedsFirstPairing() {
        let app = launch(screen: "home")
        let exchange = app.buttons["nativeHomeExchange"]
        XCTAssertTrue(exchange.waitForExistence(timeout: 12), "exchange-entry")
        XCTAssertTrue(exchange.wait(for: \.isHittable, toEqual: true, timeout: 10), "exchange-hit")
        exchange.tap()
        XCTAssertTrue(app.navigationBars["Обмен"].waitForExistence(timeout: 12), "exchange-route")
        XCTAssertTrue(app.buttons["exchangeCreate"].waitForExistence(timeout: 10), "exchange-create")
        XCTAssertTrue(app.textFields["exchangeCode"].waitForExistence(timeout: 10), "exchange-field")
        XCTAssertFalse(app.buttons["exchangeReconnect"].exists)
        XCTAssertFalse(app.buttons["exchangeBeginDisplay"].exists)
        XCTAssertEqual(app.webViews.count, 0)
    }

    @MainActor func testRealNativeLibraryPlayerAndDeviceConfirmation() throws {
        let app = launch(screen: "home")
        selectTab("Музыка", in: app)
        XCTAssertTrue(app.buttons["track-1"].waitForExistence(timeout: 12))
        XCTAssertEqual(app.webViews.count, 0, "The music library must not be a website wrapper")
        XCTAssertTrue(app.buttons["nativePlayAll"].exists)
        XCTAssertTrue(app.buttons["nativeShuffleAll"].exists)
        capture(app, "Native-Library")
        let favorites = app.buttons["nativeFavorites"]
        XCTAssertTrue(favorites.waitForExistence(timeout: 5))
        favorites.tap()
        XCTAssertTrue(app.buttons["track-1"].waitForExistence(timeout: 5))
        waitForDisappearance(app.buttons["track-2"])
        app.buttons["Все"].tap()
        XCTAssertTrue(app.buttons["track-2"].waitForExistence(timeout: 5))
        selectTab("Инструменты", in: app)
        let devices = app.buttons["nativeToolsDevices"]
        XCTAssertTrue(devices.waitForExistence(timeout: 5))
        devices.tap()
        let studio = app.buttons["native-device-1"]
        XCTAssertTrue(studio.waitForExistence(timeout: 6), "Device Студия must appear")
        studio.tap()
        XCTAssertTrue(app.buttons["Заблокировать экран"].waitForExistence(timeout: 5))
        capture(app, "Native-Device")
        let lock = app.buttons["Заблокировать экран"]
        XCTAssertTrue(lock.isHittable && lock.isEnabled)
        lock.tap()
        let cancel = app.alerts.buttons["Отмена"]
        XCTAssertTrue(cancel.waitForExistence(timeout: 5))
        cancel.tap()
        waitForDisappearance(app.alerts.firstMatch)
        XCTAssertTrue(lock.isEnabled)
        XCTAssertEqual(app.webViews.count, 0)
    }

    @MainActor func testLibraryCanSwitchBetweenRecentsSongsAndDownloads() throws {
        let app = launch(screen: "library")
        let songs = app.buttons["nativeSongs"]
        XCTAssertTrue(songs.waitForExistence(timeout: 10))
        XCTAssertTrue(app.staticTexts["Недавно добавленные"].exists)
        XCTAssertTrue(app.buttons["track-1"].exists)
        songs.tap()
        let root = app.buttons["nativeLibraryReturn"]
        XCTAssertTrue(root.waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["track-1"].exists)
        XCTAssertTrue(app.buttons["track-2"].exists)
        root.tap()
        let downloaded = app.buttons["nativeDownloaded"]
        XCTAssertTrue(downloaded.waitForExistence(timeout: 5))
        downloaded.tap()
        XCTAssertTrue(app.navigationBars["Загрузки"].waitForExistence(timeout: 5))
        XCTAssertEqual(app.webViews.count, 0)
    }

    @MainActor func testNativePlayerAndRoutesRenderWithoutWebView() throws {
        let app = launch(screen: "player")
        XCTAssertTrue(app.buttons["nativePlayerToggle"].waitForExistence(timeout: 10))
        XCTAssertEqual(app.webViews.count, 0)
        capture(app, "Native-Player")
        app.buttons["nativePlayerDevices"].tap()
        XCTAssertTrue(app.buttons["route-local"].waitForExistence(timeout: 8))
        XCTAssertTrue(app.navigationBars["Куда играть"].exists)
        XCTAssertTrue(app.buttons["route-local"].isEnabled)
        XCTAssertTrue(app.buttons["route-device-1"].isEnabled)
        XCTAssertTrue(app.buttons["route-device-2"].exists)
        XCTAssertFalse(app.buttons["route-device-2"].isEnabled, "An offline PC must not accept a playback transfer")
        XCTAssertEqual(app.webViews.count, 0)
        capture(app, "Native-Routes")
    }

    @MainActor func testNativeSearchAndLargeTextPlayerCanReachBottomControls() throws {
        let app = launch(screen: "library")
        let search = app.searchFields.firstMatch
        XCTAssertTrue(search.waitForExistence(timeout: 10)); search.tap(); search.typeText("север")
        XCTAssertTrue(app.buttons["track-2"].waitForExistence(timeout: 5))
        waitForDisappearance(app.buttons["track-1"])
        capture(app, "Native-Search")
        app.terminate()
        app.launchArguments = ["--native-ui-fixture", "--native-ui-screen", "player", "-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"]
        app.launch()
        XCTAssertTrue(app.buttons["nativePlayerToggle"].waitForExistence(timeout: 10))
        let lyrics = app.buttons["nativePlayerLyrics"]
        // Scroll the Now Playing content itself (swipe up only: a downward swipe at
        // the top edge is the dismiss gesture now, not a scroll).
        let namedScroll = app.scrollViews["nowPlayingScroll"]
        let scroll = namedScroll.exists ? namedScroll : app.scrollViews.firstMatch
        for _ in 0..<8 { if lyrics.isHittable { break }; scroll.swipeUp() }
        XCTAssertTrue(lyrics.isHittable, "Large Dynamic Type must scroll to bottom player controls")
        XCTAssertEqual(app.webViews.count, 0)
        capture(app, "Native-Player-LargeText")
        // «Ещё» lives in the pinned header, so it stays reachable after scrolling
        // to the bottom controls without swiping back (which would dismiss).
        let more = app.buttons["nativePlayerMore"]
        XCTAssertTrue(more.isHittable, "Pinned header actions must stay reachable at large text")
        XCTAssertTrue(app.buttons["nativePlayerToggle"].exists, "Now Playing must still be open after scrolling")
        more.tap()
        XCTAssertTrue(app.buttons["nativeDownload"].waitForExistence(timeout: 5), "Download remains available in native track actions")
        let shareSite = app.switches["nativeShareSite"]
        let shareReachable = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "exists == true AND isHittable == true"),
            object: shareSite
        )
        XCTAssertEqual(XCTWaiter.wait(for: [shareReachable], timeout: 5), .completed,
                       "Website sharing remains present and reachable at large Dynamic Type")
    }

    @MainActor func testNativeAlbumsAndArtistsUseActualMetadata() throws {
        let app = launch(screen: "library")
        let albums = app.buttons["nativeAlbums"]
        XCTAssertTrue(albums.waitForExistence(timeout: 10)); albums.tap()
        guard require(app.navigationBars["Альбомы"], in: app, name: "Album navigation") else { return }
        XCTAssertFalse(app.navigationBars["Исполнители"].exists, "One collection tap must not push both List-row destinations")
        let album = app.descendants(matching: .any).matching(identifier: "nativeAlbum-1").firstMatch
        guard require(album, in: app, name: "Album artwork link") else { return }
        album.tap()
        XCTAssertTrue(app.buttons["nativeCollectionPlay"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.staticTexts["Ночной маршрут"].exists)
        XCTAssertTrue(app.buttons["track-1"].exists); XCTAssertTrue(app.buttons["track-2"].exists)
        XCTAssertFalse(app.buttons["track-3"].exists)
        XCTAssertEqual(app.webViews.count, 0)
        capture(app, "Native-Album-Detail")
        app.terminate()
        app.launchArguments = ["--native-ui-fixture", "--native-ui-screen", "library"]
        app.launch()
        let artists = app.buttons["nativeArtists"]
        XCTAssertTrue(artists.waitForExistence(timeout: 10)); artists.tap()
        guard require(app.navigationBars["Исполнители"], in: app, name: "Artist navigation") else { return }
        XCTAssertTrue(app.buttons["nativeArtist-1"].waitForExistence(timeout: 8))
        capture(app, "Native-Artists")
    }

    @MainActor func testLyricsAndQueueKeepNativeControls() throws {
        let app = launch(screen: "player")
        let lyrics = app.buttons["nativePlayerLyrics"]
        XCTAssertTrue(app.buttons["nativePlayerToggle"].waitForExistence(timeout: 15))
        if !lyrics.isHittable { app.scrollViews["nowPlayingScroll"].swipeUp() }
        XCTAssertTrue(lyrics.waitForExistence(timeout: 10) && lyrics.isHittable)
        lyrics.tap()
        XCTAssertTrue(app.buttons["lyric-line-2"].waitForExistence(timeout: 8))
        XCTAssertTrue(app.buttons["nativePlayerToggle"].exists)
        capture(app, "Native-Lyrics")
        app.buttons["nativePlayerQueue"].tap()
        XCTAssertTrue(app.buttons["nativeQueueShuffle"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["nativeQueueRepeat"].exists)
        XCTAssertTrue(app.buttons["queue-track-1"].exists)
        XCTAssertEqual(app.webViews.count, 0)
        capture(app, "Native-Queue")
    }

    @MainActor private func launch(screen: String) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["--native-ui-fixture", "--native-ui-screen", screen]
        app.launch()
        XCTAssertTrue(app.wait(for: .runningForeground, timeout: 20), "fixture-foreground")
        if screen == "home" {
            // Wait for bootstrap to replace the placeholder greeting and the
            // overlaid mini player to finish mounting before the first press.
            XCTAssertTrue(app.staticTexts["Тестовый XASS"].waitForExistence(timeout: 15), "fixture-home")
            XCTAssertTrue(app.buttons["miniPlayerPlayPause"].waitForExistence(timeout: 12), "fixture-mini")
        }
        return app
    }

    @MainActor private func selectTab(_ title: String, in app: XCUIApplication) {
        let tab = app.tabBars.buttons[title]
        XCTAssertTrue(tab.waitForExistence(timeout: 10))
        XCTAssertTrue(tab.wait(for: \.isHittable, toEqual: true, timeout: 10),
                      "The mini player must not cover the \(title) tab")
        let mini = app.buttons["miniPlayerPlayPause"]
        XCTAssertTrue(mini.waitForExistence(timeout: 4))
        XCTAssertLessThanOrEqual(mini.frame.maxY, tab.frame.minY, "Mini controls must be above the tab")
        // Use the actual centre of the current native button, not XCTest's
        // inferred activation point during a floating tab-bar animation.
        XCTAssertTrue(tab.isEnabled && !tab.frame.isEmpty)
        let code = ["Главная":"home", "Музыка":"music", "Сайт":"site", "Инструменты":"tools", "Погода":"weather"][title] ?? "other"
        tab.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
        // Resolve the button again: the system may replace its accessibility
        // node when the selected item changes. Still require one tap, the
        // selected trait AND the destination's real content at the call site.
        let current = app.tabBars.buttons[title]
        XCTAssertTrue(current.wait(for: \.isSelected, toEqual: true, timeout: 10), "tab-selection-\(code)")
        XCTAssertFalse(app.buttons["nativePlayerToggle"].exists, "Tab navigation must not open the player sheet")
    }

    @MainActor private func waitForDisappearance(_ element: XCUIElement) {
        // Search is debounced and updates after the API response, not the keystroke.
        let removed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: element)
        XCTAssertEqual(XCTWaiter.wait(for: [removed], timeout: 5), .completed)
    }

    @MainActor private func capture(_ app: XCUIApplication, _ name: String) {
        let attachment = XCTAttachment(screenshot: app.screenshot())
        attachment.name = name; attachment.lifetime = .keepAlways; add(attachment)
    }
    @MainActor private func require(_ element: XCUIElement, in app: XCUIApplication, name: String, file: StaticString = #filePath, line: UInt = #line) -> Bool {
        guard element.waitForExistence(timeout: 8) else {
            capture(app, "Failure-" + name)
            let hierarchy = XCTAttachment(string: app.debugDescription)
            hierarchy.name = "Accessibility-" + name; hierarchy.lifetime = .keepAlways; add(hierarchy)
            XCTFail(name + " is missing. See the screenshot and accessibility attachment.", file: file, line: line)
            return false
        }
        return true
    }
}
