from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
LAYOUT = (ROOT / "windows" / "Xass.Native" / "MainWindow.MusicLayout.cs").read_text(encoding="utf-8")
MUSIC = (ROOT / "windows" / "Xass.Native" / "MainWindow.DesktopMusic.cs").read_text(encoding="utf-8")


class WindowsMusicVisualRefreshTests(unittest.TestCase):
    def test_shortcuts_do_not_open_a_flyout_over_the_destination(self):
        navigation = (ROOT / "windows" / "Xass.Native" / "MainWindow.Navigation.cs").read_text(encoding="utf-8")
        shortcut = navigation.split("private void SelectDesktopPage", 1)[1].split("private void AnimatePage", 1)[0]
        self.assertIn("NavigationViewDisplayMode.Expanded", shortcut)
        self.assertIn("group.IsExpanded = inline", shortcut)
        self.assertIn("Navigation.SelectedItem", shortcut)
        self.assertIn("Navigation.IsPaneOpen = false", shortcut)

    def test_library_has_clear_source_controls_and_preserves_cover_tint(self):
        for marker in ('Text = "Музыка"', 'Text = "Медиатека"', 'Content = "Мои файлы"',
                       'Content = "Сервер"', 'Header="Очередь"', 'Header="История"', 'Header="Текст"',
                       "coverPalette", "CoverPalette.Blend", "musicBackdrop", "musicArtFrame"):
            with self.subTest(marker=marker):
                self.assertIn(marker, LAYOUT)
        self.assertIn("musicBackdrop", LAYOUT.split("var atmosphere", 1)[1])

    def test_default_window_cannot_collapse_queue_under_art_or_transport(self):
        for marker in ("musicViewport.Content = musicWorkspace", "musicWorkspace.Width = width",
                       "musicWorkspace.Height = height", "MusicViewport.Measure(width, height)",
                       "Grid.SetRow(musicLibraryPane, split ? 0 : 1)",
                       "musicWorkspace.RowDefinitions[1].Height = split ? zero : star",
                       "Grid.SetRow(musicTransportControls, mode.InlineControls ? 0 : 1)",
                       "musicArtFrame.Width = musicArtFrame.Height = mode.Cover"):
            with self.subTest(marker=marker):
                self.assertIn(marker, LAYOUT)
        self.assertNotIn("musicTransport.RowDefinitions.Clear()", LAYOUT)

    def test_initial_selection_and_late_catalogue_do_not_override_local_queue(self):
        self.assertLess(MUSIC.index("BuildMusicWorkspace();"), MUSIC.index("desktopMusicActive = true;"))
        self.assertIn("if (!desktopMusicActive) return;", MUSIC)
        self.assertIn("MusicViewport.PreferCatalog(musicSourceChosen, musicQueue.Items.Count", MUSIC)
        self.assertIn("musicSourceChosen = true;", LAYOUT)
        self.assertIn("musicSourceChosen = true;", MUSIC)
        self.assertIn("musicSource.SelectedIndex = 0;", MUSIC)

    def test_rejected_device_stops_retries_and_clears_previous_catalogue(self):
        self.assertIn("!musicNeedsPairing && DateTime.UtcNow", MUSIC)
        self.assertIn("catch (MusicPairingRequiredException)", MUSIC)
        reset = MUSIC.split("private void ResetCatalogBinding", 1)[1].split("private async Task SearchDesktopMusicAsync", 1)[0]
        for marker in ("++musicSearchGeneration", "musicRows = new()", "musicTracks.ItemsSource = musicRows",
                       "musicPreviousOffsets.Clear()", "musicPendingCatalog = musicRetryCatalog = null"):
            self.assertIn(marker, reset)
        self.assertIn('SelectDesktopPage("connection")', LAYOUT)
        self.assertIn("musicCatalogPlay.IsEnabled", MUSIC)

    def test_transport_is_in_dock_and_volume_remains_available_on_compact_layout(self):
        builder = LAYOUT.split("private void BuildMusicTransport()", 1)[1].split("private void BuildMusicSections()", 1)[0]
        self.assertIn("musicTransportCard.Child=musicTransport", builder)
        self.assertIn('"MusicSeek"', builder)
        self.assertIn('"MusicVolumeMenu"', builder)
        self.assertIn("volumeButton.Flyout", builder)
        for action in ("previous", "next", "pause", "resume", "reset"):
            self.assertIn(f'action="{action}"', builder)

    def test_all_existing_music_features_and_accessibility_hooks_remain(self):
        for marker in ("MusicPrevious", "MusicNext", "MusicPause", "MusicResume", "MusicPlay", "MusicStop", "MusicSeek", "MusicVolume",
                       '"MusicServerLibrary"', '"MusicHistory"', '"MusicLyrics"', '"MusicQueueSource"'):
            with self.subTest(marker=marker):
                self.assertIn(marker, LAYOUT)
        for action in ("local_play", "catalog", "seek", "volume", "cover_sha256", "lyrics"):
            self.assertIn(action, MUSIC)
        self.assertIn("private async Task CommitMusicSeekAsync()", MUSIC)
        self.assertIn("private async Task CommitMusicVolumeAsync()", MUSIC)

    def test_high_contrast_keeps_system_colors(self):
        high_contrast = LAYOUT.split("private void UpdateMusicBackdrop()", 1)[1]
        high_contrast = high_contrast.split("uint fallback", 1)[0] if "uint fallback" in high_contrast else high_contrast
        self.assertIn("appearanceAccessibility.HighContrast", high_contrast)
        self.assertIn("UIElementType.WindowText", high_contrast)
        self.assertIn("UIElementType.Highlight", high_contrast)


if __name__ == "__main__":
    unittest.main()
