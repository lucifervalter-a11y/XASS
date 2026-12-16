import SwiftUI
import UniformTypeIdentifiers

@MainActor enum XASSStyle {
    static var background: Color { ThemeManager.shared.currentTheme.backgroundColor }
    static var surface: Color { ThemeManager.shared.currentTheme.cardColor }
    static var accent: Color { ThemeManager.shared.currentTheme.accentColor }
    static var secondary: Color { ThemeManager.shared.currentTheme.secondaryTextColor }
    static var glowingTint: Color { ThemeManager.shared.currentTheme.glowingTintColor }
    static var border: Color { ThemeManager.shared.currentTheme.borderColor }
}

@MainActor struct TrackArtwork: View {
    @ObservedObject var store: NativeStore
    let trackID: Int
    var radius: Double = 8
    var large = false
    @State private var image: UIImage?
    var body: some View {
        ZStack {
            RoundedRectangle(cornerRadius: radius).fill(large ? Color(red: 0.13, green: 0.15, blue: 0.18) : XASSStyle.surface)
            if let image = image { Image(uiImage: image).resizable().scaledToFill() }
            else { Image(systemName: "music.note").font(.system(size: large ? 64 : 24, weight: .medium)).foregroundStyle(XASSStyle.secondary) }
        }.aspectRatio(1, contentMode: .fit).clipShape(RoundedRectangle(cornerRadius: radius))
            .accessibilityHidden(true)
            .task(id: "\(trackID)-\(store.artworkRevision)") {
                // Keep the current cover until the new bytes arrive. A nil result
                // still clears a cover that artworkRevision just invalidated.
                let loaded = await store.artwork(trackID)
                guard !Task.isCancelled else { return }
                image = loaded
            }
    }
}

@MainActor struct NativeMessage: View {
    @ObservedObject var store: NativeStore
    @State private var showDiagnostics = false
    @State private var confirmRecovery = false
    var body: some View {
        if let text = store.transferFailure?.message ?? store.error ?? store.notice ?? (store.canRecoverPlayback ? "Прежний плеер давно не отвечает. Если музыка на нём остановлена, можно сбросить зависшую сессию." : nil) {
          VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .top, spacing: 10) {
                Image(systemName: store.error == nil && store.transferFailure == nil ? "checkmark.circle" : "exclamationmark.circle").foregroundStyle(store.error == nil && store.transferFailure == nil ? Color.green : Color.orange)
                Text(text).font(.callout).fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
                Button { store.error = nil; store.notice = nil; store.dismissTransferFailure() } label: { Image(systemName: "xmark").frame(width: 24, height: 24) }.accessibilityLabel("Скрыть сообщение")
            }
            if store.transferFailure != nil, let detail = store.error, detail != text {
                Text(detail).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
            if store.transferFailure != nil { NativeTransferFailureActions(store: store) }
            if store.error != nil || store.transferFailure != nil {
                Button { showDiagnostics = true } label: { Label("Отправить диагностику", systemImage: "square.and.arrow.up") }
                    .font(.subheadline).buttonStyle(.borderless).accessibilityIdentifier("musicErrorDiagnostics")
            }
            if store.canRecoverPlayback && store.transferFailure == nil {
                Button("Сбросить зависший плеер") { confirmRecovery = true }
                    .font(.subheadline).buttonStyle(.borderless).disabled(store.busy).accessibilityIdentifier("recoverStaleMusic")
            }
          }.padding(14).background(XASSStyle.surface, in: RoundedRectangle(cornerRadius: 14)).accessibilityElement(children: .contain)
                .sheet(isPresented: $showDiagnostics) {
                    NavigationStack {
                        NativeDiagnosticLogView().toolbar {
                            ToolbarItem(placement: .confirmationAction) { Button("Готово") { showDiagnostics = false } }
                        }
                    }
                }
                .confirmationDialog("Музыка на прежнем устройстве остановлена?", isPresented: $confirmRecovery, titleVisibility: .visible) {
                    Button("Да, звук остановлен — сбросить сессию") { store.run { try await store.recoverStalePlayback() } }
                    Button("Отмена", role: .cancel) {}
                } message: {
                    Text("Закройте старый плеер или остановите музыку на нём. Сервер не может выключить звук на устройстве без связи. После сброса старый плеер потеряет управление сессией.")
                }
        }
    }
}

@MainActor struct NativeTransferFailureActions: View {
    @ObservedObject var store: NativeStore
    @State private var confirmStopped = false
    var body: some View {
        if let failure = store.transferFailure {
            VStack(alignment: .leading, spacing: 10) {
                Button("Возобновить на iPhone") {
                    if store.canRecoverPlayback { confirmStopped = true }
                    else { store.run { try await store.resumeAfterTransferFailure() } }
                }.accessibilityIdentifier("handoffResumePhone")
                Button(failure.target.hasPrefix("agent:") ? "Повторить передачу на ПК" : "Повторить передачу на iPhone") {
                    store.run { try await store.retryFailedTransfer() }
                }.accessibilityIdentifier("handoffRetryTarget")
                if failure.sourceState == .unknown || failure.sourceState == .pausedOnPhone {
                    Text("Если другое устройство не отвечает, сначала остановите звук на нём. Приложение не будет считать потерю сети подтверждением остановки.")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }.buttonStyle(.borderless).disabled(store.busy)
                .confirmationDialog("Звук на прежнем устройстве точно остановлен?", isPresented: $confirmStopped, titleVisibility: .visible) {
                    Button("Да, остановлен — восстановить и слушать на iPhone") {
                        store.run { try await store.recoverStalePlayback(); try await store.resumeAfterTransferFailure() }
                    }
                    Button("Отмена", role: .cancel) {}
                } message: {
                    Text("Сервер не может остановить плеер без связи. Подтверждайте только после ручной остановки. Восстановление сверит прежнюю сессию и её версию.")
                }
        }
    }
}

@MainActor struct NativeTrackRow: View {
    @ObservedObject var store: NativeStore
    let track: LibraryTrack
    var rows: [LibraryTrack]
    var menu: () -> Void
    var body: some View {
        HStack(spacing: 12) {
            Button { store.run { try await store.play(track, rows: rows) } } label: {
                HStack(spacing: 12) {
                    TrackArtwork(store: store, trackID: track.id).frame(width: 44, height: 44)
                    VStack(alignment: .leading, spacing: 3) {
                        Text(track.title).font(.body).foregroundStyle(.white).lineLimit(2)
                        Text(track.artist.isEmpty ? "Моя коллекция" : track.artist).font(.subheadline).foregroundStyle(XASSStyle.secondary).lineLimit(1)
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }.contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(store.busy)
            .accessibilityIdentifier("track-\(track.id)")
            .accessibilityLabel("\(track.title), \(track.artist.isEmpty ? "Моя коллекция" : track.artist)")
            .accessibilityValue(NativeValue.time(track.duration))
            .accessibilityHint("Воспроизвести трек")
            Text(NativeValue.time(track.duration)).font(.caption).monospacedDigit().foregroundStyle(XASSStyle.secondary).accessibilityHidden(true)
            Button(action: menu) { Image(systemName: "ellipsis").font(.title3).frame(width: 36, height: 44).contentShape(Rectangle()) }
                .buttonStyle(.plain).foregroundStyle(.white).accessibilityLabel("Действия: \(track.title)")
        }.padding(.leading, 4).padding(.trailing, 4).padding(.vertical, 9)
    }
}

@MainActor struct NativeLibraryView: View {
    @ObservedObject var store: NativeStore
    @State private var query = ""
    @State private var filter = "all"
    @State private var importFiles = false
    @State private var selectedTrack: LibraryTrack?
    @State private var editingPlaylist = false
    @State private var playlistToEdit: LibraryPlaylist?
    @State private var searchTask: Task<Void, Never>?
    @State private var collectionRoute: String?
    var body: some View {
        NavigationStack {
            NativeLibraryBrowser(store: store, snapshot: librarySnapshot, query: $query, filter: $filter, importFiles: $importFiles,
                                 selectedTrack: $selectedTrack, editingPlaylist: $editingPlaylist, playlistToEdit: $playlistToEdit,
                                 collectionRoute: $collectionRoute)
                .equatable()
                .navigationTitle("Медиатека")
                .searchable(text: $query, placement: .navigationBarDrawer(displayMode: .always), prompt: "Поиск")
                .toolbar {
                    ToolbarItem(placement: .topBarLeading) { NavigationLink { NativeDownloadsView(store: store, audio: store.audio) } label: { Image(systemName: "arrow.down.circle") }.accessibilityLabel("Загрузки") }
                    ToolbarItem(placement: .topBarTrailing) { Button { importFiles = true } label: { Image(systemName: "plus").font(.title2) }.disabled(!store.authorized).accessibilityLabel("Добавить музыку") }
                }
                .onChange(of: query) { _, value in
                    searchTask?.cancel()
                    guard filter != "playlists" else { return }
                    let favorite = filter == "favorites"
                    searchTask = Task { try? await Task.sleep(for: .milliseconds(350)); guard !Task.isCancelled else { return }; await store.searchLibrary(query: value, favorite: favorite) }
                }
                .onChange(of: filter) { _, value in
                    searchTask?.cancel()
                    if value == "playlists" { return }
                    store.run { await store.searchLibrary(query: query, favorite: value == "favorites") }
                }
                .onDisappear { searchTask?.cancel() }
                .navigationDestination(item: $collectionRoute) { route in
                    if route == "downloads" {
                        NativeDownloadsView(store: store, audio: store.audio)
                    } else {
                        NativeCollectionLibrary(store: store, kind: route == "albums" ? .album : .artist)
                    }
                }
                .overlay { if store.loading && store.tracks.isEmpty { ProgressView() } }
                .sheet(item: $selectedTrack) { track in NativeTrackActions(store: store, track: track) }
                .sheet(isPresented: $editingPlaylist) { NativePlaylistEditor(store: store, playlist: playlistToEdit) }
                .sheet(isPresented: $importFiles) { NativeMusicImportView(store: store) }
        }
    }

    /// Value snapshot so list equality never reads the main-actor store.
    private var librarySnapshot: NativeLibrarySnapshot {
        NativeLibrarySnapshot(
            rows: store.rows(filter: filter, query: ""),
            playlists: store.playlists.filter { query.isEmpty || $0.name.localizedCaseInsensitiveContains(query) },
            filter: filter,
            query: query,
            authorized: store.authorized,
            busy: store.busy,
            error: store.error,
            notice: store.notice,
            transferFailure: store.transferFailure,
            canRecoverPlayback: store.canRecoverPlayback,
            libraryHasMore: store.libraryHasMore,
            libraryLoadingMore: store.libraryLoadingMore,
            // Loading only affects the empty-state row. Background refreshes of
            // an already visible library must not rebuild the scroll container.
            loading: store.tracks.isEmpty && store.loading,
            isMusicImporting: store.isMusicImporting,
            hasImportResults: !store.musicImportResults.isEmpty
        )
    }
}

/// Fields that actually change the library list. Playback position, volume and artworkRevision are absent on purpose.
private struct NativeLibrarySnapshot: Equatable {
    var rows: [LibraryTrack]
    var playlists: [LibraryPlaylist]
    var filter: String
    var query: String
    var authorized: Bool
    var busy: Bool
    var error: String?
    var notice: String?
    var transferFailure: NativeTransferFailure?
    var canRecoverPlayback: Bool
    var libraryHasMore: Bool
    var libraryLoadingMore: Bool
    var loading: Bool
    var isMusicImporting: Bool
    var hasImportResults: Bool
}

/// The track list ignores playback ticks. Rebuilding it on every store publish snaps the scroll offset back to the top.
private struct NativeLibraryBrowser: View, Equatable {
    let store: NativeStore
    let snapshot: NativeLibrarySnapshot
    @Binding var query: String
    @Binding var filter: String
    @Binding var importFiles: Bool
    @Binding var selectedTrack: LibraryTrack?
    @Binding var editingPlaylist: Bool
    @Binding var playlistToEdit: LibraryPlaylist?
    @Binding var collectionRoute: String?
    @State private var scrolledTrackID: Int?

    static func == (lhs: Self, rhs: Self) -> Bool { lhs.snapshot == rhs.snapshot }
    private var rows: [LibraryTrack] { snapshot.rows }

    @State private var songs = false
    @Environment(\.dynamicTypeSize) private var textSize

    var body: some View {
        Group {
            if LibraryLanding.usesGrid(filter: snapshot.filter, query: snapshot.query, songs: songs) {
                landing
            } else {
                songBrowser
            }
        }
        .refreshable { await store.refresh() }
    }

    private var landing: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                if !snapshot.authorized { NativeLoginPrompt(store: store) }
                if snapshot.error != nil || snapshot.notice != nil ||
                   snapshot.transferFailure != nil || snapshot.canRecoverPlayback {
                    NativeMessage(store: store)
                }
                if snapshot.isMusicImporting || snapshot.hasImportResults {
                    Button { importFiles = true } label: {
                        if snapshot.isMusicImporting { NativeMusicImportStatus(store: store) }
                        else { Label("Результат импорта", systemImage: "tray.full") }
                    }
                    .accessibilityIdentifier("musicImportStatus")
                }
                LibraryDirectory(filter: $filter, route: $collectionRoute, songs: $songs)
                if !rows.isEmpty {
                    recentHeading
                    covers
                    if snapshot.libraryLoadingMore {
                        ProgressView().frame(maxWidth: .infinity)
                    } else if snapshot.libraryHasMore {
                        Button("Показать ещё") { store.run { await store.loadMoreTracks() } }
                            .frame(maxWidth: .infinity, minHeight: 44)
                            .accessibilityIdentifier("nativeLibraryMore")
                    }
                } else if snapshot.authorized && !snapshot.loading {
                    ContentUnavailableView {
                        Label("Ваша музыка — здесь", systemImage: "music.note")
                    } description: {
                        Text("Добавьте аудиофайл или ZIP из приложения «Файлы».")
                    } actions: {
                        Button("Выбрать файлы") { importFiles = true }.buttonStyle(.bordered)
                    }
                }
            }
            .padding(.horizontal, 20).padding(.bottom, 24)
            .frame(maxWidth: 850).frame(maxWidth: .infinity)
        }
        .background(Color.black)
        // The cover grid follows the directory. Restoring to its first
        // artwork used to jump over the directory after leaving Songs.
        .accessibilityIdentifier("nativeLibraryLanding")
    }

    private var recentHeading: some View {
        let layout = textSize.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading)) : AnyLayout(HStackLayout())
        return layout {
            Text("Недавно добавленные").font(.title2.bold())
                .frame(maxWidth: .infinity, alignment: .leading)
                .accessibilityAddTraits(.isHeader)
            HStack(spacing: 4) {
                Button { store.run { try await store.playAll(rows, shuffled: false) } } label: {
                    Image(systemName: "play.fill").frame(width: 44, height: 44)
                        .background(.white, in: Circle()).foregroundStyle(.black)
                }
                .accessibilityLabel("Слушать всё").accessibilityIdentifier("nativePlayAll")
                Button { store.run { try await store.playAll(rows, shuffled: true) } } label: {
                    Image(systemName: "shuffle").frame(width: 44, height: 44)
                        .background(.white.opacity(0.13), in: Circle()).foregroundStyle(.white)
                }
                .accessibilityLabel("Перемешать").accessibilityIdentifier("nativeShuffleAll")
            }.buttonStyle(MusicPressStyle()).disabled(snapshot.busy)
        }
    }

    private var covers: some View {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: textSize.isAccessibilitySize ? 245 : 129),
                                      spacing: 14, alignment: .top)], spacing: 18) {
            ForEach(rows) { track in
                LibraryArtworkTile(store: store, track: track, busy: snapshot.busy,
                    listen: { store.run { try await store.play(track, rows: rows) } },
                    actions: { selectedTrack = track })
                    .id(track.id)
                    .onAppear {
                        if track.id == rows.last?.id { store.run { await store.loadMoreTracks() } }
                    }
            }
        }
    }

    private var songBrowser: some View {
        List {
            if snapshot.query.isEmpty {
                Button {
                    songs = false
                    filter = "all"
                } label: { Label("Медиатека", systemImage: "chevron.left") }
                    .buttonStyle(.plain)
                    .foregroundStyle(Color.pink)
                    .accessibilityIdentifier("nativeLibraryReturn")
                    .listRowBackground(Color.clear).listRowSeparator(.hidden)
            }
            if !snapshot.authorized {
                NativeLoginPrompt(store: store).listRowBackground(Color.clear).listRowSeparator(.hidden)
            }
            if snapshot.error != nil || snapshot.notice != nil || snapshot.transferFailure != nil || snapshot.canRecoverPlayback { NativeMessage(store: store).listRowBackground(Color.clear).listRowSeparator(.hidden) }
            Picker("Библиотека", selection: $filter) {
                Text("Все").tag("all"); Text("Избранное").tag("favorites"); Text("Плейлисты").tag("playlists")
            }.pickerStyle(.segmented).listRowInsets(EdgeInsets(top: 8, leading: 16, bottom: 12, trailing: 16)).listRowBackground(Color.clear).listRowSeparator(.hidden)
            if snapshot.isMusicImporting || snapshot.hasImportResults {
                Button { importFiles = true } label: {
                    if snapshot.isMusicImporting { NativeMusicImportStatus(store: store) }
                    else { Label("Результат импорта", systemImage: "tray.full").font(.callout) }
                }.buttonStyle(.plain).listRowBackground(Color.clear).accessibilityIdentifier("musicImportStatus")
            }
            if snapshot.filter == "playlists" {
                Button { playlistToEdit = nil; editingPlaylist = true } label: { Label("Создать плейлист", systemImage: "plus") }.listRowBackground(Color.clear)
                ForEach(snapshot.playlists) { playlist in
                    NavigationLink { NativePlaylistView(store: store, playlistID: playlist.id) } label: {
                        Label { VStack(alignment: .leading) { Text(playlist.name); Text("Треков: \(playlist.trackIDs.count)").font(.caption).foregroundStyle(.secondary) } } icon: { Image(systemName: "music.note.list").frame(width: 34) }
                    }.listRowBackground(XASSStyle.surface)
                }
            } else {
                // Server already filtered by q / favorite; keep local filter only as a light safety net.
                if !rows.isEmpty {
                    HStack(spacing: 10) {
                        Button { store.run { try await store.playAll(rows, shuffled: false) } } label: { Label("Слушать всё", systemImage: "play.fill").frame(maxWidth: .infinity) }.accessibilityIdentifier("nativePlayAll")
                        Button { store.run { try await store.playAll(rows, shuffled: true) } } label: { Label("Перемешать", systemImage: "shuffle").frame(maxWidth: .infinity) }.accessibilityIdentifier("nativeShuffleAll")
                    }.buttonStyle(.bordered).font(.subheadline.weight(.medium)).disabled(snapshot.busy)
                        .listRowInsets(EdgeInsets(top: 0, leading: 16, bottom: 10, trailing: 16)).listRowSeparator(.hidden).listRowBackground(Color.clear)
                }
                ForEach(rows) { track in
                    NativeTrackRow(store: store, track: track, rows: rows) { selectedTrack = track }
                        .id(track.id)
                        .listRowInsets(EdgeInsets(top: 1, leading: 16, bottom: 1, trailing: 16)).listRowSeparator(.hidden).listRowBackground(Color.clear)
                        .overlay(alignment: .bottom) { Divider().padding(.leading, 72).padding(.trailing, 16).opacity(0.35) }
                        .onAppear { if track.id == rows.last?.id { store.run { await store.loadMoreTracks() } } }
                }
                if snapshot.libraryLoadingMore {
                    HStack { Spacer(); ProgressView(); Spacer() }
                        .listRowBackground(Color.clear).listRowSeparator(.hidden)
                }
                if snapshot.libraryHasMore && !snapshot.libraryLoadingMore && !rows.isEmpty {
                    Button("Показать ещё") { store.run { await store.loadMoreTracks() } }
                        .listRowBackground(Color.clear).accessibilityIdentifier("nativeLibraryMore")
                }
                if rows.isEmpty && snapshot.authorized && !snapshot.loading {
                    ContentUnavailableView(snapshot.query.isEmpty ? "Ваша музыка — здесь" : "Ничего не найдено", systemImage: "music.note", description: Text(snapshot.query.isEmpty ? "Добавьте свои аудиофайлы кнопкой «+»." : "Попробуйте другое название или исполнителя.")).listRowBackground(Color.clear)
                }
            }
        }.listStyle(.plain).scrollContentBackground(.hidden).background(XASSStyle.background)
            .scrollPosition(id: $scrolledTrackID, anchor: .top)
    }
}

@MainActor struct NativeQueueView: View {
    @ObservedObject var store: NativeStore
    @Environment(\.dismiss) private var dismiss
    var body: some View {
        NavigationStack {
            List {
                HStack(spacing: 12) {
                    Button { store.run { try await store.setQueueMode(shuffled: !store.shuffle) } } label: { Label("Перемешать", systemImage: "shuffle").frame(maxWidth: .infinity) }.tint(store.shuffle ? .white : XASSStyle.secondary).accessibilityIdentifier("nativeQueueShuffle")
                    Button { store.run { try await store.setQueueMode(repeatMode: store.repeatMode == "off" ? "all" : store.repeatMode == "all" ? "one" : "off") } } label: { Label(store.repeatMode == "one" ? "Один трек" : "Повтор", systemImage: store.repeatMode == "one" ? "repeat.1" : "repeat").frame(maxWidth: .infinity) }.tint(store.repeatMode == "off" ? XASSStyle.secondary : .white).accessibilityIdentifier("nativeQueueRepeat")
                }.buttonStyle(.bordered).disabled(!store.canEditQueue).listRowBackground(Color.clear).listRowSeparator(.hidden)
                Section(store.queue.isEmpty ? "Выбрать из библиотеки" : "Следующие треки") {
                    ForEach(store.queue.isEmpty ? store.tracks : store.queue) { track in
                        Button { store.run { try await store.play(track); dismiss() } } label: {
                            HStack(spacing: 12) {
                                TrackArtwork(store: store, trackID: track.id).frame(width: 44, height: 44)
                                VStack(alignment: .leading, spacing: 4) { Text(track.title).foregroundStyle(.white).lineLimit(2); Text(track.artist).font(.caption).foregroundStyle(.secondary).lineLimit(1) }
                                Spacer(); if track.id == store.currentID { Image(systemName: "waveform").foregroundStyle(.white) }
                            }.padding(.vertical, 4)
                        }.disabled(store.busy).listRowBackground(Color.clear).accessibilityIdentifier("queue-track-\(track.id)")
                    }
                }
                NativeMessage(store: store).listRowBackground(Color.clear)
            }.listStyle(.plain).scrollContentBackground(.hidden).background(XASSStyle.background).navigationTitle("Очередь").toolbar { Button("Готово") { dismiss() } }
        }.tint(.white)
    }
}

@MainActor struct NativeTrackActions: View {
    @ObservedObject var store: NativeStore
    let track: LibraryTrack
    var onDelete: ((Int) -> Void)? = nil
    @Environment(\.dismiss) private var dismiss
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    @State private var confirmDelete = false
    @State private var acting = false
    @State private var selectedDetent: PresentationDetent = .medium
    private var current: LibraryTrack { store.resolvedTrack(track) }
    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                // List virtualises rows outside its visible viewport. At the
                // accessibility text sizes that made essential actions vanish
                // from both VoiceOver and keyboard navigation until the list
                // was scrolled. Keep the two playback actions in a real,
                // non-lazy primary-action card above the scrolling content.
                VStack(spacing: 0) {
                    if track.id == store.currentID {
                        Toggle(isOn: Binding(get: { store.shareSite }, set: { desired in store.run { try await store.setSharing(desired) } })) {
                            Label(store.shareSaving ? "Сохраняю…" : "Показывать на сайте", systemImage: "dot.radiowaves.left.and.right")
                        }
                        .padding(16)
                        .disabled(store.shareSaving || store.busy)
                        .accessibilityIdentifier("nativeShareSite")
                        Divider().padding(.leading, 52)
                    }
                    Button { perform { try await store.download(track) } } label: {
                        Label("Сохранить на iPhone", systemImage: "arrow.down.circle")
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .contentShape(Rectangle())
                            .padding(16)
                    }
                    .buttonStyle(.plain)
                    .disabled(store.audio.downloadIDs.contains(track.id))
                    .accessibilityIdentifier("nativeDownload")
                }
                .background(XASSStyle.surface, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                .padding(.horizontal, 16)
                .padding(.vertical, 8)

                List {
                    Section("Таймер сна") {
                        if let remaining = store.audio.sleepTimerRemainingText {
                            HStack {
                                Label("Активен: \(remaining)", systemImage: "moon.fill").foregroundStyle(XASSStyle.accent)
                                Spacer()
                                Button("Отключить", role: .destructive) { store.audio.cancelSleepTimer() }
                            }
                        }
                        Menu {
                            Button("15 минут") { store.audio.setSleepTimer(minutes: 15) }
                            Button("30 минут") { store.audio.setSleepTimer(minutes: 30) }
                            Button("45 минут") { store.audio.setSleepTimer(minutes: 45) }
                            Button("1 час") { store.audio.setSleepTimer(minutes: 60) }
                            Button("В конце этого трека") { store.audio.setSleepTimerAtTrackEnd() }
                            if store.audio.sleepTimerEndDate != nil || store.audio.sleepTimerAtTrackEnd {
                                Button("Отключить таймер", role: .destructive) { store.audio.cancelSleepTimer() }
                            }
                        } label: {
                            Label(store.audio.sleepTimerEndDate != nil || store.audio.sleepTimerAtTrackEnd ? "Изменить таймер сна" : "Таймер сна", systemImage: "moon.stars")
                        }
                    }
                    Section("Скорость воспроизведения") {
                        HStack(spacing: 8) {
                            ForEach([Float(0.75), 1.0, 1.25, 1.5, 2.0], id: \.self) { rate in
                                Button {
                                    store.audio.setPlaybackRate(rate)
                                } label: {
                                    Text(rate == 1.0 ? "1x" : String(format: "%.2gx", rate))
                                        .font(.caption.weight(store.audio.playbackRate == rate ? .bold : .regular))
                                        .frame(maxWidth: .infinity)
                                        .padding(.vertical, 7)
                                        .background(store.audio.playbackRate == rate ? XASSStyle.accent : XASSStyle.surface, in: RoundedRectangle(cornerRadius: 8))
                                        .foregroundStyle(.white)
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                    Button { perform { try await store.favorite(current) } } label: { Label(current.favorite ? "Убрать из избранного" : "В избранное", systemImage: "heart") }
                    NavigationLink { NativeEnrichmentView(store: store, trackID: track.id) } label: {
                        Label("Текст и информация о песне", systemImage: "sparkle.magnifyingglass")
                    }.accessibilityIdentifier("nativeTrackInformation")
                    Section("Обложка") {
                        NativeArtworkPicker(store: store, trackID: track.id)
                    }
                    Section("Добавить в плейлист") {
                        if store.playlists.isEmpty { Text("Создайте плейлист на вкладке «Плейлисты».").foregroundStyle(.secondary) }
                        ForEach(store.playlists) { playlist in Button(playlist.name) { perform { try await store.savePlaylist(id: playlist.id, name: playlist.name, trackIDs: playlist.trackIDs.contains(track.id) ? playlist.trackIDs : playlist.trackIDs + [track.id]) } } }
                    }
                    Button("Убрать из библиотеки", role: .destructive) { confirmDelete = true }
                    NativeMessage(store: store)
                }
                .accessibilityIdentifier("nativeTrackActionsList")
            }
            .background(XASSStyle.background)
            .disabled(acting).navigationTitle(track.title).navigationBarTitleDisplayMode(.inline).toolbar { Button("Готово") { dismiss() }.disabled(acting) }
                .confirmationDialog("Убрать трек из библиотеки? Файл останется на сервере для восстановления.", isPresented: $confirmDelete, titleVisibility: .visible) { Button("Убрать трек", role: .destructive) { perform { try await store.deleteTrack(track); onDelete?(track.id) } } }
        }
        .presentationDetents([.medium, .large], selection: $selectedDetent)
        .interactiveDismissDisabled(acting)
        .tint(XASSStyle.accent)
        .onAppear {
            // A half-height sheet leaves too little usable scroll area at the
            // accessibility sizes. It remains resizable, but starts expanded.
            if dynamicTypeSize.isAccessibilitySize { selectedDetent = .large }
        }
    }
    private func perform(_ action: @escaping () async throws -> Void) {
        guard !acting else { return }
        acting = true
        store.run { defer { acting = false }; try await action(); dismiss() }
    }
}

@MainActor struct NativePlaylistView: View {
    @ObservedObject var store: NativeStore
    let playlistID: Int
    @State private var editing = false
    @State private var confirmDelete = false
    @State private var tracks: [LibraryTrack] = []
    @State private var loading = false
    @State private var selectedTrack: LibraryTrack?
    @Environment(\.dismiss) private var dismiss
    private var playlist: LibraryPlaylist? { store.playlists.first { $0.id == playlistID } }
    var body: some View {
        List {
            if let playlist = playlist {
                if !tracks.isEmpty {
                    HStack {
                        Button { store.run { try await store.playAll(tracks, shuffled: false) } } label: { Label("Слушать", systemImage: "play.fill") }
                        Spacer()
                        Button { store.run { try await store.playAll(tracks, shuffled: true) } } label: { Label("Перемешать", systemImage: "shuffle") }
                    }.buttonStyle(.bordered).disabled(store.busy)
                }
                ForEach(tracks) { track in
                    NativeTrackRow(store: store, track: track, rows: tracks) { selectedTrack = track }.listRowBackground(Color.clear).listRowSeparator(.hidden)
                }
                if tracks.isEmpty && !loading { ContentUnavailableView("В плейлисте пока нет треков", systemImage: "music.note.list", description: Text("Добавьте музыку через меню «Изменить».")) }
                NativeMessage(store: store)
                Text("Треков в плейлисте: \(playlist.trackIDs.count)").font(.caption).foregroundStyle(.secondary)
            }
        }
        .navigationTitle(playlist?.name ?? "Плейлист")
        .toolbar {
            Menu {
                Button("Изменить") { editing = true }
                Button("Удалить плейлист", role: .destructive) { confirmDelete = true }
            } label: {
                Image(systemName: "ellipsis")
            }
        }
            .task(id: playlist?.trackIDs) { await loadTracks() }
            .refreshable { await loadTracks() }
            .overlay { if loading && tracks.isEmpty { ProgressView() } }
            .sheet(isPresented: $editing, onDismiss: { Task { await loadTracks() } }) { NativePlaylistEditor(store: store, playlist: playlist) }
            .sheet(item: $selectedTrack, onDismiss: { Task { await loadTracks() } }) { track in NativeTrackActions(store: store, track: track) }
            .confirmationDialog("Удалить плейлист? Треки останутся в библиотеке.", isPresented: $confirmDelete, titleVisibility: .visible) { Button("Удалить", role: .destructive) { if let playlist = playlist { store.run { try await store.deletePlaylist(playlist) }; dismiss() } } }
    }
    private func loadTracks() async {
        guard let playlist = playlist, !loading else { return }
        loading = true; defer { loading = false }
        do { tracks = try await store.playlistTracks(playlist) }
        catch is CancellationError { }
        catch { store.handle(error) }
    }
}

@MainActor struct NativePlaylistEditor: View {
    @ObservedObject var store: NativeStore
    let playlist: LibraryPlaylist?
    @State private var name = ""
    @State private var selected = Set<Int>()
    @State private var saving = false
    @State private var tracks: [LibraryTrack] = []
    @State private var loading = false
    @State private var nextOffset: Int? = 0
    @Environment(\.dismiss) private var dismiss
    var body: some View {
        NavigationStack {
            Form {
                TextField("Название плейлиста", text: $name).accessibilityIdentifier("playlistName")
                Section("Треки") {
                    ForEach(tracks) { track in Toggle(track.title, isOn: Binding(get: { selected.contains(track.id) }, set: { if $0 { selected.insert(track.id) } else { selected.remove(track.id) } })) }
                    if loading { ProgressView("Загрузка библиотеки…") }
                    else if nextOffset != nil { Button("Показать ещё треки") { Task { await loadMore() } } }
                }
                NativeMessage(store: store)
            }.navigationTitle(playlist == nil ? "Новый плейлист" : "Изменить плейлист")
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Отмена") { dismiss() }
                            .disabled(saving)
                    }
                    ToolbarItem(placement: .confirmationAction) {
                        Button("Сохранить") {
                            saving = true
                            store.run {
                                defer { saving = false }
                                let preserved = (playlist?.trackIDs ?? []).filter { selected.contains($0) }
                                let ids = preserved + tracks.filter { selected.contains($0.id) && !preserved.contains($0.id) }.map(\.id)
                                try await store.savePlaylist(id: playlist?.id, name: String(name.prefix(160)), trackIDs: ids)
                                dismiss()
                            }
                        }
                        .disabled(saving || name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }
                }
                .onAppear { name = playlist?.name ?? ""; selected = Set(playlist?.trackIDs ?? []) }
                .task { await loadMore() }
        }.interactiveDismissDisabled(saving)
    }
    private func loadMore() async {
        guard !loading, let offset = nextOffset else { return }
        loading = true; defer { loading = false }
        do {
            let result = try await store.fetchLibraryPage(offset: offset, limit: 200)
            let seen = Set(tracks.map(\.id))
            tracks += result.tracks.filter { !seen.contains($0.id) }
            nextOffset = result.hasMore ? result.nextOffset : nil
            if let next = nextOffset, next <= offset { nextOffset = nil }
        } catch is CancellationError { }
        catch { store.handle(error) }
    }
}
