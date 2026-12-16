import Foundation
import Combine
import UIKit

struct NativeTransferFailure: Equatable {
    enum SourceState: Equatable { case pausedOnPhone, playingOnPhone, confirmedStopped, unknown }
    let target: String
    let outputID: String
    let trackID: Int
    let position: Double
    let exactStoppedPosition: Double?
    let sourceState: SourceState
    var targetName: String { target.hasPrefix("agent:") ? String(target.dropFirst(6)) : "iPhone" }
    var message: String {
        let prefix = "Передача на \(targetName) не подтверждена. "
        switch sourceState {
        case .pausedOnPhone: return prefix + "iPhone на паузе; состояние другого устройства неизвестно. Выберите, где продолжить."
        case .playingOnPhone: return prefix + "Музыка продолжает играть на iPhone."
        case .confirmedStopped: return prefix + "Остановка прежнего плеера подтверждена, запуск нового — нет. Автоматического возврата не будет."
        case .unknown: return prefix + "Состояние прежнего плеера неизвестно. Другой звук автоматически не запускается."
        }
    }
}

/// Playback ticks stay off NativeStore. A half-second position update must not
/// invalidate the library list or reset its scroll offset.
@MainActor final class NativePlaybackClock: ObservableObject {
    @Published var position: Double = 0
    @Published var duration: Double = 0
    @Published var sampleAt = Date.distantPast
    @Published var projectionLimit: TimeInterval = 0
}

@MainActor final class NativeStore: ObservableObject {
    let api: OwnerService
    let audio: AudioController
    private var lanOffer: NativeLanOffer?
    let authorization: NativeActionAuthorization
    let sessionKey: String
    let clientID: String
    @Published var tracks: [LibraryTrack] = []
    @Published var playlists: [LibraryPlaylist] = []
    @Published var devices: [NativeDevice] = []
    @Published var players: [RemotePlayer] = []
    @Published var outputs: [PlayerOutput] = []
    @Published var authorized = false {
        didSet { if !authorized { exchangeIdentity = nil } }
    }
    @Published private(set) var exchangeIdentity: String?
    @Published var loading = false
    @Published var busy = false
    @Published var error: String?
    @Published var notice: String?
    @Published var showLogin = false
    @Published var showEnrollment = false
    @Published var showPlayer = false
    @Published var currentID: Int? { didSet { if oldValue != currentID { lyricsTrackChanged() } } }
    /// Synced lyrics for the current track (prefetches the next one).
    let lyrics: SyncedLyricsStore
    @Published var selectedDevice = "local"
    @Published private(set) var canonicalClientID = ""
    @Published private(set) var canRecoverPlayback = false
    private var canonicalSessionKey = ""
    private var canonicalRevision = 0
    private var canonicalDevice = "local"
    private var canonicalDetail: String?
    @Published var outputID = "default"
    @Published var playbackState = "stopped"
    let playback = NativePlaybackClock()
    var position: Double {
        get { playback.position }
        set { playback.position = newValue }
    }
    var duration: Double {
        get { playback.duration }
        set { playback.duration = newValue }
    }
    private(set) var playbackSampleAt: Date {
        get { playback.sampleAt }
        set { playback.sampleAt = newValue }
    }
    private(set) var playbackProjectionLimit: TimeInterval {
        get { playback.projectionLimit }
        set { playback.projectionLimit = newValue }
    }
    @Published var volume: Double = 70
    @Published var shareSite = false
    @Published var shareSaving = false
    @Published var shuffle = false
    @Published var queueSaving = false
    @Published var repeatMode = "off"
    @Published var uploadName: String?
    @Published var uploadProgress: Double = 0
    @Published private(set) var musicImport: NativeMusicImportProgress?
    @Published private(set) var musicImportResults: [NativeMusicImportResult] = []
    private var musicImportTask: Task<Void, Never>?
    private var standaloneUpload = false
    @Published private(set) var libraryHasMore = false
    @Published private(set) var libraryLoadingMore = false
    @Published private(set) var transferStatus: String?
    @Published private(set) var transferProgress: Double = 0
    @Published private(set) var transferFailure: NativeTransferFailure?
    private var libraryRequest = UUID()
    private var libraryPageRequest = UUID()
    private var knownTracks: [Int: LibraryTrack] = [:]
    private var libraryNextOffset: Int?
    private var libraryQuery = ""
    private var libraryFavorite = false
    private let libraryPageSize = 50
    private var transferCancelled = false
    private var activeTransferID: String?
    private enum TransferKind { case handoff, remoteCommand }
    private var activeTransferKind: TransferKind?
    /// User explicitly chose a route via AirPlay-like picker. Until then, play on this iPhone.
    private var userPickedRoute = false
    @Published var showRoutePicker = false
    var confirmationActivity: ((Bool) -> Void)?
    var canSendActions: () -> Bool = { UIApplication.shared.applicationState == .active }
    private(set) var queue: [LibraryTrack] = []
    private var baseQueue: [LibraryTrack] = []
    private var ownsSession = false
    private var offlinePlayback = false
    private var suppressReports = false
    private var reportTask: Task<Void, Never>?
    private var pendingReport: [String: Any]?
    private var pollTask: Task<Void, Never>?
    private var sessionWrite: Task<[String: Any], Error>?
    private var sessionWriteID = UUID()
    private var generation = UUID()
    private var inboxBusy = false
    private var transferPending = false
    private var outputRequest = UUID()
    private var acknowledgedCommands: [String: [String: Any]] = [:]
    private let imageCache = NSCache<NSNumber, UIImage>()
    private var missingArtwork = Set<Int>()
    @Published private(set) var artworkBytes = 0
    @Published private(set) var artworkRevision = 0
    @Published private(set) var lyricsRevision = 0
    private var maxUpload = 256 * 1024 * 1024
    private var maxArchiveUpload = 256 * 1024 * 1024
    var musicImportFileLimit: Int { maxUpload }
    var musicImportArchiveLimit: Int { maxArchiveUpload }
    var isMusicImporting: Bool { musicImport != nil || standaloneUpload }
    private var lastAudioDiagnosticFailed = false
    /// Toast shown when a chosen/current PC is gone and this iPhone plays instead.
    static let pcOfflineNotice = "ПК не в сети, играет на iPhone"
    /// Shown while a live PC has not yet confirmed play/resume.
    static let pcConnectingText = "Подключаемся к ПК…"
    static let playingHereNotice = "Играет на iPhone"
    /// Name of the PC we are waiting for; the UI then offers «Играть на iPhone».
    @Published private(set) var pcConnecting: String?
    private var pcWaitAbandoned = false
    /// Server detail for a PC lease whose heartbeat is stale.
    static let pcOfflineServerDetail = "Компьютер не в сети"
    /// A PC must answer the reachability check within this time, else the
    /// iPhone plays by itself. Tests may shorten it.
    var pcResponseDeadline: TimeInterval = 2
    /// Resume on a PC must be ACKed by its agent (5 s command poll) in time,
    /// otherwise the iPhone continues. The PC drops the expired command.
    var pcStartAckDeadline: TimeInterval = 12
    /// Last live PC playback sample: the server keeps the stale lease position
    /// once the PC disappears, so the phone resumes from what it last saw.
    private var pcLastSample: (device: String, trackID: Int, position: Double, at: Date, playing: Bool)?

    init(api: OwnerService, audio: AudioController) {
        self.api = api; self.audio = audio; authorization = NativeActionAuthorization(api: api)
        lyrics = SyncedLyricsStore(namespace: api.origin.namespace)
        lyrics.attach(api)
        sessionKey = Self.persistedID("native-player-", origin: api.origin)
        clientID = Self.persistedID("native-client-", origin: api.origin)
        imageCache.countLimit = 80; imageCache.totalCostLimit = 16 * 1024 * 1024
        audio.configure(api.origin)
        audio.emit = { [weak self] event in self?.audioEvent(event) }
        audio.reportSession = { [weak self] snapshot in self?.queueReport(snapshot) }
        audio.canResumePlayback = { [weak self] in
            guard let self = self else { return false }
            return !self.transferPending && (self.ownsSession || self.offlinePlayback)
        }
        audio.requestTicket = { [weak self] id, done in
            Task { @MainActor in
                guard let self = self else { done(.failure(OwnerAPIError.signedOut)); return }
                do { done(.success(try await self.ticket(id))) } catch { done(.failure(error)) }
            }
        }
        audio.requestDownloadTicket = { [weak self] id, done in
            Task { @MainActor in
                guard let self else { done(.failure(OwnerAPIError.signedOut)); return }
                do { done(.success(try await self.downloadTicket(id))) } catch { done(.failure(error)) }
            }
        }
    }
    private static func persistedID(_ prefix: String, origin: ServerOrigin) -> String {
        let name = prefix + origin.namespace
        if let data = SecureStore.load(name), let value = String(data: data, encoding: .utf8), value.count >= 16, value.count <= 64 { return value }
        let value = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        try? SecureStore.save(Data(value.utf8), name: name); return value
    }
    func resolvedTrack(_ track: LibraryTrack) -> LibraryTrack {
        knownTracks[track.id] ?? tracks.first(where: { $0.id == track.id }) ?? queue.first(where: { $0.id == track.id }) ?? track
    }
    var currentTrack: LibraryTrack? {
        guard let id = currentID else { return nil }
        if let track = tracks.first(where: { $0.id == id }) ?? queue.first(where: { $0.id == id }) ?? knownTracks[id] { return track }
        if let saved = audio.downloads.first(where: { $0.id == id }) { return LibraryTrack(saved) }
        return audio.cachedTracks.first(where: { $0.id == id }).map { LibraryTrack($0.track) }
    }
    var otherLocal: Bool { selectedDevice == "local" && canonicalDevice == "local" && !canonicalSessionKey.isEmpty && (canonicalSessionKey != sessionKey || (!canonicalClientID.isEmpty && canonicalClientID != clientID)) }
    var deviceLabel: String { selectedDevice == "local" ? (otherLocal ? "Другое устройство" : "Этот iPhone") : String(selectedDevice.dropFirst(6)) }
    var playing: Bool { playbackState == "playing" }
    /// The PC ("agent:<name>") that owns the server session while this iPhone
    /// is not playing itself. Transport controls then drive that PC remotely
    /// instead of pulling the music onto the phone.
    var pcRemoteSource: String? {
        guard canonicalDevice.hasPrefix("agent:"), !ownsSession, !offlinePlayback, !transferPending,
              currentID != nil, playbackState != "unavailable", pcIsLive(canonicalDevice) else { return nil }
        return canonicalDevice
    }
    /// A PC is only an output (like AirPlay). It counts as present only while
    /// its music heartbeat is fresh. Unknown PCs are left to the server, which
    /// answers at once when the PC is gone.
    func pcIsLive(_ device: String) -> Bool {
        guard device.hasPrefix("agent:") else { return false }
        let name = String(device.dropFirst(6))
        if let player = players.first(where: { $0.id == name }) { return player.online }
        return true
    }
    /// Device that is audible right now: "local", "agent:<name>" or "other_local".
    var playingDevice: String { pcRemoteSource ?? (otherLocal ? "other_local" : selectedDevice) }
    var playingDeviceName: String {
        if let pc = pcRemoteSource { return String(pc.dropFirst(6)) }
        return deviceLabel
    }
    func pcTransportLabel(_ name: String) -> String? {
        guard let transport = players.first(where: { $0.id == name })?.mediaTransport else { return nil }
        switch transport {
        case "lan_check": return "Проверяю локальную сеть…"
        case "lan": return "Напрямую по локальной сети"
        case "server_fallback": return "Через сервер · локальная сеть недоступна"
        case "server": return "Через защищённый сервер"
        case "local_file": return "Локальный файл на ПК"
        default: return nil
        }
    }
    private func lyricsTrackChanged() {
        let list = queue.isEmpty ? tracks : queue
        let next = currentID.flatMap { id in list.firstIndex { $0.id == id } }.flatMap { list.indices.contains($0 + 1) ? list[$0 + 1].id : nil }
        lyrics.trackChanged(to: currentID, next: next)
    }
    var canEditQueue: Bool { !queueSaving && !busy && (authorized || offlinePlayback) }
    var enrolled: Bool { authorization.identity.enrolled }
    func rows(filter: String, query: String, playlist: LibraryPlaylist? = nil) -> [LibraryTrack] {
        var rows = playlist.map { p in p.trackIDs.compactMap { id in tracks.first { $0.id == id } ?? knownTracks[id] } } ?? tracks
        if filter == "favorites" { rows = rows.filter(\.favorite) }
        let search = query.trimmingCharacters(in: .whitespacesAndNewlines)
        if !search.isEmpty { rows = rows.filter { ($0.title + " " + $0.artist + " " + $0.album).localizedCaseInsensitiveContains(search) } }
        return rows
    }
    func run(_ action: @escaping () async throws -> Void) {
        Task { do { try await action() } catch is CancellationError {} catch { self.handle(error) } }
    }
    func handle(_ failure: Error) {
        if let apiError = failure as? OwnerAPIError {
            if apiError.status == 401 { authorized = false; ownsSession = false; showLogin = true }
            if apiError.status == 428 { showEnrollment = true }
        }
        error = failure.localizedDescription
    }
    private func libraryPath(offset: Int, query: String = "", favorite: Bool = false, playlist: Int? = nil,
                             limit: Int? = nil) -> String {
        var parts = URLComponents()
        parts.path = "/api/mini/music/library"
        let boundedLimit = min(2000, max(1, limit ?? libraryPageSize))
        parts.queryItems = [URLQueryItem(name: "limit", value: String(boundedLimit)), URLQueryItem(name: "offset", value: String(offset))]
        let search = query.trimmingCharacters(in: .whitespacesAndNewlines)
        if !search.isEmpty { parts.queryItems?.append(URLQueryItem(name: "q", value: search)) }
        if favorite { parts.queryItems?.append(URLQueryItem(name: "favorite", value: "true")) }
        if let playlist { parts.queryItems?.append(URLQueryItem(name: "playlist", value: String(playlist))) }
        // Form-style query parsers interpret an unescaped plus sign as a space.
        return parts.string!.replacingOccurrences(of: "+", with: "%2B")
    }
    private func remember(_ values: [LibraryTrack]) {
        for track in values { knownTracks[track.id] = track }
    }
    private func applyLibraryPage(_ page: [String: Any], append: Bool) {
        let incoming = (page["tracks"] as? [[String: Any]] ?? []).compactMap(LibraryTrack.init)
        remember(incoming)
        var seen = Set(append ? tracks.map(\.id) : [])
        let unique = incoming.filter { seen.insert($0.id).inserted }
        let nextTracks = append ? tracks + unique : unique
        if nextTracks != tracks { tracks = nextTracks }
        if let lists = page["playlists"] as? [[String: Any]] {
            let parsed = lists.compactMap(LibraryPlaylist.init)
            if parsed != playlists { playlists = parsed }
        }
        if let limit = NativeMusicImportPolicy.integer(page["max_upload_bytes"]), limit > 0, limit <= 256 * 1024 * 1024 { maxUpload = limit }
        if let limit = NativeMusicImportPolicy.integer(page["max_archive_upload_bytes"]), limit > 0, limit <= NativeMusicImportPolicy.maximumArchiveBytes { maxArchiveUpload = limit }
        else { maxArchiveUpload = maxUpload }
        let more = page["has_more"] as? Bool == true
        if libraryHasMore != more { libraryHasMore = more }
        libraryNextOffset = page["next_offset"] as? Int
    }
    func refresh() async {
        guard !loading else { return }
        let request = UUID(); libraryRequest = request; loading = true
        defer { if libraryRequest == request { loading = false } }
        do {
            let bootstrap = try await api.request("/api/mini/bootstrap", method: "GET", body: nil)
            try Task.checkCancellation()
            guard libraryRequest == request else { return }
            let identity = bootstrap["user"] as? [String: Any]
            let owner = identity?["is_owner"] as? Bool == true ? identity?["id"] as? Int : nil
            exchangeIdentity = ExchangePair.identity(origin: api.origin, owner: owner ?? 0,
                                                       enrollment: authorization.identity.record?.deviceID ?? "")
            devices = (bootstrap["sources"] as? [[String: Any]] ?? []).compactMap(NativeDevice.init)
            // Refresh every row already loaded instead of replacing a long
            // library with page one. This also removes deleted tail rows and
            // keeps has_more/next_offset aligned with the server.
            let refreshLimit = min(2000, max(libraryPageSize, tracks.count))
            let library = try await api.request(libraryPath(offset: 0, query: libraryQuery, favorite: libraryFavorite,
                                                           limit: refreshLimit), method: "GET", body: nil)
            try Task.checkCancellation()
            guard libraryRequest == request else { return }
            applyLibraryPage(library, append: false)
            authorized = true; showLogin = false; error = nil
            try await refreshSession()
        } catch is CancellationError {} catch { if libraryRequest == request { handle(error) } }
    }
    func loadMoreTracks() async {
        guard libraryHasMore, !libraryLoadingMore, !loading, let offset = libraryNextOffset else { return }
        let request = libraryRequest, pageRequest = UUID(); libraryPageRequest = pageRequest
        libraryLoadingMore = true
        defer { if libraryPageRequest == pageRequest { libraryLoadingMore = false } }
        do {
            let page = try await api.request(libraryPath(offset: offset, query: libraryQuery, favorite: libraryFavorite), method: "GET", body: nil)
            try Task.checkCancellation()
            guard libraryRequest == request else { return }
            applyLibraryPage(page, append: true)
        } catch is CancellationError {} catch { if libraryRequest == request { handle(error) } }
    }
    func searchLibrary(query: String, favorite: Bool = false) async {
        let request = UUID(); libraryRequest = request
        libraryPageRequest = UUID(); libraryLoadingMore = false
        libraryQuery = query; libraryFavorite = favorite; loading = true
        defer { if libraryRequest == request { loading = false } }
        do {
            let library = try await api.request(libraryPath(offset: 0, query: query, favorite: favorite), method: "GET", body: nil)
            try Task.checkCancellation()
            guard libraryRequest == request else { return }
            applyLibraryPage(library, append: false)
            authorized = true; error = nil
        } catch is CancellationError {} catch { if libraryRequest == request { handle(error) } }
    }
    func playlistTracks(_ playlist: LibraryPlaylist) async throws -> [LibraryTrack] {
        var result: [LibraryTrack] = [], seen = Set<Int>(), offset = 0
        repeat {
            try Task.checkCancellation()
            let page = try await api.request(libraryPath(offset: offset, playlist: playlist.id), method: "GET", body: nil)
            try Task.checkCancellation()
            let values = (page["tracks"] as? [[String: Any]] ?? []).compactMap(LibraryTrack.init)
            remember(values)
            result.append(contentsOf: values.filter { seen.insert($0.id).inserted })
            guard page["has_more"] as? Bool == true else { return result }
            guard let next = page["next_offset"] as? Int, next > offset else { throw OwnerAPIError.invalidResponse }
            offset = next
        } while true
    }
    func fetchLibraryPage(offset: Int, limit: Int = 200) async throws -> (tracks: [LibraryTrack], hasMore: Bool, nextOffset: Int?) {
        let page = try await api.request(libraryPath(offset: offset, limit: limit), method: "GET", body: nil)
        let values = (page["tracks"] as? [[String: Any]] ?? []).compactMap(LibraryTrack.init)
        remember(values)
        let hasMore = page["has_more"] as? Bool == true
        let next = page["next_offset"] as? Int
        return (tracks: values, hasMore: hasMore, nextOffset: next)
    }

    func openRoutePicker() {
        // Mutually exclusive: close player sheet while choosing route.
        showPlayer = false
        showLogin = false
        showEnrollment = false
        showRoutePicker = true
    }

    func pickRoute(device: String, output: String? = nil) async throws {
        guard !busy else { return }
        if currentID != nil {
            showRoutePicker = true; showPlayer = false
            do {
                // Keep the source route until its player has been paused and acknowledged.
                if device.hasPrefix("agent:"), let id = currentID {
                    // Preparation leaves the source alone; once it has stopped,
                    // failure requires an explicit, confirmed retry.
                    try await transferToPC(device, trackID: id, startPosition: position, output: output)
                    // Offline PC: the iPhone kept playing, the route stays "iPhone".
                    if selectedDevice == device { userPickedRoute = true }
                } else {
                    try await transfer(to: device, trackID: currentID, startPosition: position, output: output)
                    userPickedRoute = true
                }
                showRoutePicker = false
            } catch {
                showRoutePicker = true
                throw error
            }
        } else {
            userPickedRoute = true; selectedDevice = device; outputID = output ?? "default"
            showRoutePicker = false
            notice = device == "local" ? "Будет играть на этом iPhone" : "Устройство выбрано"
        }
    }

    /// Background/locked iPhone still owns the audible source: ACK stop from session poll.
    private func acknowledgePendingHandoff(from session: [String: Any]) async {
        guard let transferID = session["active_transfer_id"] as? String,
              (session["active_transfer_status"] as? String) == "waiting",
              let sourceKey = session["active_transfer_source_key"] as? String,
              sourceKey == sessionKey else { return }
        suppressReports = true; audio.pause(); suppressReports = false
        let position = audio.exactPosition()
        ownsSession = false
        _ = try? await api.request("/api/mini/music/transfers/" + OwnerAPI.pathComponent(transferID) + "/ack", method: "POST", body: ["session_key": sessionKey, "position": position, "revision": session["active_transfer_revision"] as? Int ?? 0])
    }

    func cancelTransfer() {
        guard busy else { return }
        NativeDiagnostics.shared.record(operation: .musicTransfer, step: .cancelled, error: .cancelled)
        transferCancelled = true; generation = UUID()
        transferStatus = "Отменяю на сервере…"; notice = "Переключение отменено"
        guard let id = activeTransferID, let kind = activeTransferKind else { return }
        let path = cancellationPath(id, kind: kind)
        Task { _ = try? await api.request(path, method: "POST", body: nil) }
    }
    private func cancellationPath(_ id: String, kind: TransferKind) -> String {
        let prefix = kind == .remoteCommand ? "/api/mini/music/session/commands/" : "/api/mini/music/transfers/"
        return prefix + OwnerAPI.pathComponent(id) + "/cancel"
    }
    private func cancelServerOperation(_ path: String, method: String = "POST") async {
        // Cleanup must outlive cancellation of the view/task that started it.
        // OwnerAPI rejects new requests from already cancelled tasks.
        let cleanup = Task { try await api.request(path, method: method, body: nil) }
        _ = try? await cleanup.value
    }

    func foreground(_ active: Bool) {
        pollTask?.cancel(); pollTask = nil
        guard active else { return }
        pollTask = Task { [weak self] in
            guard let self = self else { return }
            await self.refresh()
            while !Task.isCancelled {
                do { try await Task.sleep(for: .seconds(5)); try Task.checkCancellation(); if self.authorized { await self.processInbox(); if !self.busy { try await self.refreshSession() } } }
                catch is CancellationError { break }
                catch { self.handle(error) }
            }
        }
    }
    func disconnect() {
        exchangeIdentity = nil
        cancelMusicImport()
        generation = UUID(); libraryRequest = UUID(); loading = false; foreground(false); ownsSession = false; pendingReport = nil; suppressReports = true
        reportTask?.cancel(); reportTask = nil; audio.disconnect(); imageCache.removeAllObjects(); transferFailure = nil
        (api as? OwnerAPI)?.invalidate()
    }
    private var sessionRefreshFailure: String?
    func refreshSession() async throws {
        do {
            try await loadSession()
            if let previous = sessionRefreshFailure, error == previous { error = nil }
            sessionRefreshFailure = nil
        } catch {
            if !(error is CancellationError) { sessionRefreshFailure = error.localizedDescription }
            throw error
        }
    }
    private func loadSession() async throws {
        let pcBefore = pcRemoteSource
        let pcWasAudible = pcBefore != nil && ["playing", "loading"].contains(playbackState)
        let trackBefore = currentID
        let response = try await api.request("/api/mini/music/session", method: "GET", body: nil)
        let session = response["session"] as? [String: Any] ?? [:]
        let serverKey = session["session_key"] as? String
        if ownsSession && serverKey != nil && serverKey != sessionKey {
            generation = UUID(); ownsSession = false; suppressReports = true; audio.pause(); suppressReports = false; pendingReport = nil
        }
        if !offlinePlayback && (!ownsSession || selectedDevice != "local") { applySession(session) }
        await acknowledgePendingHandoff(from: session)
        if ownsSession && !queueSaving, let ids = session["queue"] as? [Int], !ids.isEmpty {
            let mode = session["repeat_mode"] as? String ?? repeatMode
            let next = ids.compactMap { id in tracks.first { $0.id == id } ?? knownTracks[id] ?? queue.first { $0.id == id } }
            let queueChanged = next.map(\.id) != queue.map(\.id)
            if queueChanged {
                objectWillChange.send()
                queue = next
                baseQueue = queue
            }
            let modeChanged = repeatMode != mode
            if modeChanged { repeatMode = mode }
            if queueChanged || modeChanged { applyNativeQueue() }
        }
        let result = try await api.request("/api/mini/music/players", method: "GET", body: nil)
        adoptPlayers((result["players"] as? [[String: Any]] ?? []).compactMap(RemotePlayer.init))
        // /session reconciles queue-command ACKs with heartbeat freshness.
        // /players supplies discovery/capabilities only: its raw heartbeat can
        // still describe the previous track during server-owned auto-advance.
        // A missing heartbeat can be a VPN partition while buffered PC audio
        // continues. Report uncertainty; never start another output blindly.
        if let pc = pcBefore, pcWasAudible, let id = trackBefore, !busy, !ownsSession, !offlinePlayback, !transferPending,
           canonicalDevice == pc, currentID == id, playbackState == "unavailable" || !pcIsLive(pc) {
            notice = "Связь с ПК потеряна. Звук на другом устройстве не подтверждён. Выберите устройство вручную."
        }
    }
    private func applySession(_ value: [String: Any]) {
        publishIfChanged(\.currentID, value["track_id"] as? Int)
        publishIfChanged(\.canonicalClientID, value["client_id"] as? String ?? "")
        canonicalSessionKey = value["session_key"] as? String ?? ""
        canonicalDevice = value["device"] as? String ?? "local"
        canonicalRevision = value["revision"] as? Int ?? 0
        let recoverable = value["recovery_available"] as? Bool == true && canonicalDevice == "local" && canonicalSessionKey != sessionKey
        publishIfChanged(\.canRecoverPlayback, recoverable)
        if userPickedRoute || transferPending { publishIfChanged(\.selectedDevice, value["device"] as? String ?? selectedDevice) }
        else { publishIfChanged(\.selectedDevice, "local") }
        let state = value["state"] as? String ?? "stopped"
        publishIfChanged(\.playbackState, state)
        // Keep disconnected PC state visible without claiming it is silent.
        let rawDetail = value["detail"] as? String
        let detail = state == "unavailable" && canonicalDevice.hasPrefix("agent:") && rawDetail == Self.pcOfflineServerDetail ? nil : rawDetail
        if let detail = detail { publishIfChanged(\.error, detail) }
        else if error == canonicalDetail { publishIfChanged(\.error, nil) }
        canonicalDetail = detail
        position = NativeValue.number(value["position"]); duration = currentTrack?.duration ?? 0
        if canonicalDevice.hasPrefix("agent:"), state != "unavailable", let id = currentID {
            pcLastSample = (canonicalDevice, id, position, Date(), ["playing", "loading"].contains(state))
        }
        publishIfChanged(\.outputID, value["output_id"] as? String ?? "default")
        publishIfChanged(\.volume, NativeValue.number(value["volume"], fallback: volume))
        if !shareSaving { publishIfChanged(\.shareSite, value["share_site"] as? Bool ?? shareSite) }
        if !queueSaving, let ids = value["queue"] as? [Int], !ids.isEmpty {
            let next = ids.compactMap { id in tracks.first { $0.id == id } ?? knownTracks[id] ?? queue.first { $0.id == id } }
            if next.map(\.id) != queue.map(\.id) {
                objectWillChange.send()
                queue = next
            }
            if baseQueue.isEmpty { baseQueue = queue }
        }
        if let mode = value["repeat_mode"] as? String, ["off", "one", "all"].contains(mode) { publishIfChanged(\.repeatMode, mode) }
        playbackSampleAt = Date()
        playbackProjectionLimit = NativeLyricsClock.projectionLimit(serverTime: value["server_time"] as? String, updatedAt: value["updated_at"] as? String)
        lyrics.tick(position: position, trackID: currentID)
    }
    /// Heartbeat position on a PC player is not shown in the library. Rewriting it
    /// every poll used to publish the whole store and snap the track list upward.
    private func adoptPlayers(_ next: [RemotePlayer]) {
        let changed = next.count != players.count || zip(next, players).contains { lhs, rhs in
            lhs.id != rhs.id || lhs.online != rhs.online || lhs.available != rhs.available
                || lhs.trackID != rhs.trackID || lhs.state != rhs.state || lhs.outputID != rhs.outputID
                || lhs.mediaTransport != rhs.mediaTransport || lhs.error != rhs.error
        }
        if changed { players = next }
        let source = changed ? next : players
        var nextDevices = devices
        var devicesChanged = false
        for index in nextDevices.indices {
            if let player = source.first(where: { $0.id == nextDevices[index].name }), nextDevices[index].online != player.online {
                nextDevices[index].online = player.online
                devicesChanged = true
            }
        }
        if devicesChanged { devices = nextDevices }
    }
    private func publishIfChanged<T: Equatable>(_ keyPath: ReferenceWritableKeyPath<NativeStore, T>, _ value: T) {
        if self[keyPath: keyPath] != value { self[keyPath: keyPath] = value }
    }
    private func audioEvent(_ value: [String: Any]) {
        if value["action"] != nil { objectWillChange.send(); return }
        guard selectedDevice == "local", ownsSession || offlinePlayback || transferPending else { return }
        if let id = value["trackId"] as? Int, id > 0, id != currentID {
            currentID = id
            // Slide the bounded AVPlayer queue window as long libraries advance.
            applyNativeQueue()
        }
        let nextState = value["state"] as? String ?? playbackState
        let audioFailed = value["error"] != nil || nextState == "error"
        if nextState != playbackState || audioFailed != lastAudioDiagnosticFailed {
            NativeDiagnostics.shared.record(operation: .audioPlayback,
                step: audioFailed ? .failed : nextState == "loading" ? .waiting : .completed,
                target: .localPlayer, error: audioFailed ? .invalidState : .none)
        }
        lastAudioDiagnosticFailed = audioFailed
        publishIfChanged(\.playbackState, nextState)
        position = NativeValue.number(value["position"]); duration = NativeValue.number(value["duration"], fallback: duration)
        playbackSampleAt = Date()
        playbackProjectionLimit = NativeLyricsClock.maximumProjection
        lyrics.tick(position: position, trackID: currentID)
        if let gain = value["playback_gain"] as? Double, gain.isFinite {
            publishIfChanged(\.volume, min(100, max(0, gain)))
        }
        if let message = value["error"] as? String { publishIfChanged(\.error, message) }
    }
    func ticket(_ trackID: Int, purpose: String = "listen") async throws -> String {
        let result = try await api.request("/api/mini/music/tracks/\(trackID)/ticket", method: "POST", body: ["purpose": purpose])
        return try ticketURL(result, trackID: trackID)
    }
    private func downloadTicket(_ trackID: Int) async throws -> DownloadTicket {
        let result = try await api.request("/api/mini/music/tracks/\(trackID)/ticket", method: "POST", body: ["purpose": "download"])
        return try DownloadTicket(url: ticketURL(result, trackID: trackID), expiresIn: result["expires_in"])
    }
    private func ticketURL(_ result: [String: Any], trackID: Int) throws -> String {
        guard let path = result["path"] as? String else { throw OwnerAPIError.invalidResponse }
        _ = try api.origin.mediaURL(path, trackID: trackID)
        var parts = URLComponents(url: api.origin.url.appendingPathComponent("proxy.php"), resolvingAgainstBaseURL: false)!
        parts.queryItems = [.init(name: "_binary", value: "1"), .init(name: "_media", value: "1"), .init(name: "_p", value: path)]
        return parts.url!.absoluteString
    }
    func artwork(_ id: Int) async -> UIImage? {
        let key = NSNumber(value: id)
        let revision = artworkRevision
        if let image = imageCache.object(forKey: key) { return image }
        if missingArtwork.contains(id) { return nil }
        do {
            guard let data = try await api.artwork(trackID: id), let image = UIImage(data: data) else {
                if artworkRevision == revision { missingArtwork.insert(id) }
                return nil
            }
            // A cover invalidated mid-flight must not be written back as the new one.
            guard artworkRevision == revision else { return imageCache.object(forKey: key) }
            imageCache.setObject(image, forKey: key, cost: data.count)
            return image
        } catch { return nil }
    }
    func replaceArtwork(_ id: Int, jpeg: Data) async throws {
        guard id > 0, !jpeg.isEmpty, jpeg.count <= NativeArtworkUploadPolicy.maximumUploadBytes,
              let image = UIImage(data: jpeg) else { throw OwnerAPIError.invalidResponse }
        let response = try await api.upload("/api/mini/music/tracks/\(id)/artwork", data: jpeg,
                                            headers: ["Content-Type": "image/jpeg"])
        guard let receipt = response["artwork"] as? [String: Any], receipt["source"] as? String == "owner",
              receipt["content_type"] as? String == "image/jpeg" else { throw OwnerAPIError.invalidResponse }
        imageCache.setObject(image, forKey: NSNumber(value: id), cost: jpeg.count)
        missingArtwork.remove(id)
        artworkRevision &+= 1
        if currentID == id { audio.setNowPlayingArtwork(image, for: id) }
        notice = "Обложка обновлена."
    }
    func applyEnrichedTrack(_ response: [String: Any]) {
        guard let value = response["track"] as? [String: Any], var track = LibraryTrack(value) else { return }
        let previous = knownTracks[track.id] ?? tracks.first(where: { $0.id == track.id }) ?? queue.first(where: { $0.id == track.id })
        if let previous {
            // A partial payload must not replace the song the player is already showing.
            if value["title"] as? String == nil { track.title = previous.title }
            if value["artist"] as? String == nil { track.artist = previous.artist }
            if value["album"] as? String == nil { track.album = previous.album }
            if value["duration"] as? NSNumber == nil { track.duration = previous.duration }
            if value["favorite"] as? Bool == nil { track.favorite = previous.favorite }
            if value["mime"] as? String == nil { track.mime = previous.mime }
            if value["filename"] as? String == nil { track.filename = previous.filename }
        }
        knownTracks[track.id] = track
        if let index = tracks.firstIndex(where: { $0.id == track.id }), tracks[index] != track { tracks[index] = track }
        if let index = queue.firstIndex(where: { $0.id == track.id }), queue[index] != track { queue[index] = track }
        if let index = baseQueue.firstIndex(where: { $0.id == track.id }), baseQueue[index] != track { baseQueue[index] = track }
        imageCache.removeObject(forKey: NSNumber(value: track.id)); missingArtwork.remove(track.id)
        artworkRevision &+= 1
    }
    func enrichTrack(_ id: Int, refresh: Bool = false) async throws -> [String: Any] {
        let response = try await api.request("/api/mini/music/tracks/\(id)/enrichment", method: "POST", body: ["refresh": refresh])
        try applyEnrichmentMutationReceipt(response)
        return response
    }
    func applyEnrichmentMutationReceipt(_ response: [String: Any]) throws {
        // A dismissed view does not undo a successful server mutation. Refresh
        // shared lyrics/artwork first; only view-local state stops on cancellation.
        applyEnrichedTrack(response)
        invalidateLyrics()
        try Task.checkCancellation()
    }
    // Only successful owner mutations call this. Applying a GET response must
    // not invalidate its own lyrics request and create a reload loop.
    func invalidateLyrics() { lyricsRevision &+= 1 }
    /// Keeps watching a PC transcription after the song sheet closes, then refreshes lyrics once.
    private var transcriptionFollow: PCTranscriptionModel?
    func followPCTranscription(trackID: Int) {
        transcriptionFollow?.stop()
        let model = PCTranscriptionModel()
        transcriptionFollow = model
        model.start(api: api, trackID: trackID, notifyIfAlreadyDone: true) { [weak self] in
            guard let self else { return }
            self.lyrics.invalidate(trackID)
            self.invalidateLyrics()
        }
    }
    func clearArtworkCache() {
        imageCache.removeAllObjects(); missingArtwork.removeAll(); artworkBytes = 0
        artworkRevision &+= 1
        notice = "Кэш обложек очищен. Скачанная музыка не затронута."
    }
    func playOffline(_ track: DownloadedTrack) {
        transferFailure = nil
        var seen = Set<Int>()
        baseQueue = (audio.downloads + audio.cachedTracks.map(\.track)).filter { seen.insert($0.id).inserted }.map(LibraryTrack.init)
        queue = shuffle ? baseQueue.shuffled() : baseQueue
        remember(queue)
        ownsSession = false; offlinePlayback = true; suppressReports = true; selectedDevice = "local"; currentID = track.id; canonicalSessionKey = ""; canonicalClientID = clientID
        audio.playOffline(track); applyNativeQueue(); suppressReports = false; showPlayer = true
    }
    func play(_ track: LibraryTrack, rows: [LibraryTrack]? = nil) async throws {
        guard !busy else { return }
        remember(rows ?? [track])
        if let rows = rows { baseQueue = rows; queue = shuffle ? rows.shuffled() : rows }
        if queue.isEmpty { baseQueue = tracks; queue = shuffle ? tracks.shuffled() : tracks }
        if !queue.contains(where: { $0.id == track.id }) { queue.insert(track, at: 0) }
        // An already idle source starts locally; active foreign sources use a handoff.
        if selectedDevice == "local" || selectedDevice.isEmpty || !selectedDevice.hasPrefix("agent:") {
            try await playLocal(track, startPosition: 0)
        } else {
            try await transferToPC(selectedDevice, trackID: track.id, startPosition: 0)
        }
    }

    /// Check the chosen PC promptly; a failed handoff requires an explicit retry.
    private func transferToPC(_ device: String, trackID: Int, startPosition: Double?, output: String? = nil) async throws {
        let resumeAt = startPosition ?? currentPlaybackPosition(trackID)
        guard pcIsLive(device), await pcReachable(device) else {
            try await playOnPhoneAfterPCLoss(trackID: trackID, position: resumeAt); return
        }
        pcWaitAbandoned = false; pcConnecting = String(device.dropFirst(6))
        defer { pcConnecting = nil }
        do { try await transfer(to: device, trackID: trackID, startPosition: startPosition, output: output) }
        catch where pcWaitAbandoned {
            // «Играть на iPhone» while waiting: the handoff was cancelled on the server.
            pcConnecting = nil
            try await playOnPhoneAfterPCLoss(trackID: trackID, position: resumeAt, notice: Self.playingHereNotice)
        }
        catch {
            pcConnecting = nil
            // The separate transferFailure banner describes the safe playback
            // state. Preserve the actual cause (including protocol upgrade,
            // permissions and transport errors) for its detail and diagnostics.
            throw error
        }
    }

    /// Resume the current PC without starting a second output on an ambiguous timeout.
    private func resumeOnPC(_ device: String, trackID: Int) async throws {
        let resumeAt = pcResumePosition(trackID)
        guard await pcReachable(device) else { try await playOnPhoneAfterPCLoss(trackID: trackID, position: resumeAt); return }
        let name = String(device.dropFirst(6))
        pcWaitAbandoned = false; pcConnecting = name; transferStatus = Self.pcConnectingText; transferProgress = 0.1
        defer { pcConnecting = nil; if transferStatus == Self.pcConnectingText { transferStatus = nil; transferProgress = 0 } }
        do {
            let expires = Int(Date().timeIntervalSince1970 + pcStartAckDeadline + 1)
            _ = try await control("resume", extra: ["expires_at": expires], source: name, ackDeadline: pcStartAckDeadline, abandonable: true)
            pcConnecting = nil; transferStatus = nil; transferProgress = 0
            try await refreshSession()
        } catch where pcWaitAbandoned {
            pcConnecting = nil; transferStatus = nil; transferProgress = 0
            // A late resume must not make the PC audible next to the iPhone.
            let api = self.api
            Task { _ = try? await api.request("/api/mini/music/control", method: "POST", body: [
                "source_name": name, "action": "pause", "expires_at": Int(Date().timeIntervalSince1970) + 30]) }
            try await playOnPhoneAfterPCLoss(trackID: trackID, position: resumeAt, notice: Self.playingHereNotice)
        } catch where Self.isPCFailure(error) {
            pcConnecting = nil; transferStatus = nil; transferProgress = 0
            throw OwnerAPIError(status: 409, message: "ПК не подтвердил запуск. Автоматическое воспроизведение на iPhone отключено до подтверждения остановки ПК.")
        }
    }

    /// «Играть на iPhone» while a PC has not confirmed play/resume yet.
    func playHereInsteadOfPC() {
        guard pcConnecting != nil, !pcWaitAbandoned else { return }
        pcWaitAbandoned = true
        if activeTransferKind == .handoff { cancelTransfer() }
    }

    private func playOnPhoneAfterPCLoss(trackID: Int, position start: Double, notice message: String = NativeStore.pcOfflineNotice) async throws {
        guard let track = knownTracks[trackID] ?? tracks.first(where: { $0.id == trackID }) ?? queue.first(where: { $0.id == trackID })
                ?? (currentID == trackID ? currentTrack : nil) else {
            throw OwnerAPIError(status: 404, message: "Трек недоступен")
        }
        userPickedRoute = false
        let alreadyHere = selectedDevice == "local" && ownsSession && currentID == trackID && audio.hasPlayableItem
        selectedDevice = "local"
        if alreadyHere {
            // The iPhone is already audible (e.g. PC picked while playing here).
            if !playing { audio.resume() }
        } else {
            outputID = "default"
            try await playLocal(track, startPosition: start)
        }
        if ownsSession && selectedDevice == "local" {
            error = nil; notice = message
            Task { @MainActor [weak self] in
                try? await Task.sleep(nanoseconds: 4_000_000_000)
                if self?.notice == message { self?.notice = nil }
            }
        }
    }

    /// Fresh reachability probe bounded by `pcResponseDeadline`.
    private func pcReachable(_ device: String) async -> Bool {
        guard device.hasPrefix("agent:") else { return false }
        do {
            let result = try await withinPCDeadline { [api] in try await api.request("/api/mini/music/players", method: "GET", body: nil) }
            adoptPlayers((result["players"] as? [[String: Any]] ?? []).compactMap(RemotePlayer.init))
        } catch { return false }
        return pcIsLive(device)
    }

    func withinPCDeadline(_ operation: @escaping @MainActor () async throws -> [String: Any]) async throws -> [String: Any] {
        let seconds = max(0.05, pcResponseDeadline)
        return try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<[String: Any], Error>) in
            let gate = NativeDeadlineGate()
            let work = Task { @MainActor in
                do { let value = try await operation(); if gate.claim() { continuation.resume(returning: value) } }
                catch { if gate.claim() { continuation.resume(throwing: error) } }
            }
            Task { @MainActor in
                try? await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
                if gate.claim() { work.cancel(); continuation.resume(throwing: NativePCUnreachable()) }
            }
        }
    }

    static func isPCFailure(_ error: Error) -> Bool {
        if error is CancellationError { return false }
        if let failure = error as? OwnerAPIError { return ![400, 401, 403, 404, 415].contains(failure.status) }
        return true
    }

    private func currentPlaybackPosition(_ trackID: Int) -> Double {
        if selectedDevice == "local", ownsSession || offlinePlayback, audio.hasPlayableItem { return audio.exactPosition() }
        return pcResumePosition(trackID)
    }

    /// Where the PC was when last seen alive, projected while it was playing.
    func pcResumePosition(_ trackID: Int) -> Double {
        var value = position
        if let sample = pcLastSample, sample.trackID == trackID {
            let elapsed = sample.playing ? min(30, max(0, Date().timeIntervalSince(sample.at))) : 0
            value = sample.position + elapsed
        }
        let limit = duration > 0 ? duration : (currentTrack?.duration ?? 0)
        return max(0, limit > 0 ? min(value, limit) : value)
    }

    /// Reserve the canonical session before starting AVPlayer, so a rejected
    /// ownership claim never leaves two audible players or false "playing" UI.
    private func playLocal(_ track: LibraryTrack, startPosition: Double) async throws {
        guard !busy else { return }; busy = true
        defer { busy = false }
        let nextGeneration = UUID(); generation = nextGeneration
        transferCancelled = false
        error = nil
        NativeDiagnostics.shared.record(operation: .audioPlayback, step: .started, target: .localPlayer)
        let url: String
        if audio.downloads.contains(where: { $0.id == track.id }) || audio.cachedTracks.contains(where: { $0.id == track.id }) { url = "" }
        else { url = try await ticket(track.id) }
        try Task.checkCancellation()
        guard generation == nextGeneration, !transferCancelled else { throw CancellationError() }
        var claim = snapshot(state: "loading", position: startPosition)
        claim["track_id"] = track.id; claim["device"] = "local"; claim["takeover"] = true
        claim["volume"] = 100 // Local system volume stays entirely under iOS control.
        claim["queue"] = Array(queue.prefix(2000)).map(\.id); claim["repeat_mode"] = repeatMode
        let response: [String: Any]
        suppressReports = true; pendingReport = nil
        do { response = try await writeSession(claim, explicit: true) }
        catch let failure as OwnerAPIError where failure.status == 409 && failure.detail?["code"] as? String == "transfer_required" {
            NativeDiagnostics.shared.record(operation: .musicSession, step: .requested, target: .localPlayer, error: .conflict)
            suppressReports = false; busy = false
            try await transfer(to: "local", trackID: track.id, startPosition: startPosition)
            return
        } catch { suppressReports = false; throw error }
        suppressReports = false
        if Task.isCancelled || generation != nextGeneration || transferCancelled {
            claim["state"] = "paused"; claim["takeover"] = false
            _ = try? await writeSession(claim, explicit: true)
            throw CancellationError()
        }
        if let session = response["session"] as? [String: Any] { applySession(session) }
        offlinePlayback = false; selectedDevice = "local"; currentID = track.id
        canonicalSessionKey = sessionKey; canonicalClientID = clientID; canonicalDevice = "local"; ownsSession = true; position = startPosition
        audio.handle(try NativeAudioCommand(["action": "play", "trackId": track.id, "title": track.title, "artist": track.artist,
            "url": url, "position": startPosition, "session": snapshot(), "queue": NativeValue.queue(queue, currentID: track.id), "repeat": repeatMode]))
        transferFailure = nil
        showPlayer = true
    }
    func playAll(_ rows: [LibraryTrack], shuffled: Bool) async throws {
        guard !rows.isEmpty, !busy else { return }
        shuffle = shuffled; baseQueue = rows; queue = shuffled ? rows.shuffled() : rows
        if let track = queue.first { try await play(track) }
    }
    func transfer(to device: String, trackID: Int? = nil, startPosition: Double? = nil, output: String? = nil) async throws {
        guard !busy else { return }; busy = true
        transferFailure = nil; error = nil; notice = nil
        let diagnosticTarget: NativeDiagnosticTarget = device == "local" ? .localPlayer : .pcPlayer
        NativeDiagnostics.shared.record(operation: .musicTransfer, step: .started, target: diagnosticTarget)
        defer { busy = false; transferStatus = nil; transferProgress = 0; activeTransferID = nil; activeTransferKind = nil }
        let nextGeneration = UUID(); generation = nextGeneration; transferPending = true; transferCancelled = false; activeTransferKind = .handoff
        defer { transferPending = false }
        if offlinePlayback { suppressReports = true; audio.pause(); suppressReports = false }
        let chosenID = trackID ?? currentID
        guard let chosenID = chosenID else { selectedDevice = device; outputID = output ?? "default"; return }
        let ownedSource = selectedDevice == "local" && (ownsSession || (canonicalDevice == "local" && canonicalSessionKey == sessionKey))
        let chosenOutput = output ?? (device == selectedDevice ? outputID : "default")
        let requestedPosition = startPosition ?? currentPlaybackPosition(chosenID)
        var stoppedHere: Double?, stoppedElsewhere: Double?, transferCompleted = false
        defer {
            if !transferCompleted, !transferCancelled, generation == nextGeneration {
                let source: NativeTransferFailure.SourceState = stoppedHere != nil ? .pausedOnPhone
                    : stoppedElsewhere != nil ? .confirmedStopped
                    : ownedSource && audio.state == "playing" ? .playingOnPhone : .unknown
                let exact = stoppedHere ?? stoppedElsewhere
                transferFailure = NativeTransferFailure(target: device, outputID: chosenOutput, trackID: chosenID,
                    position: exact ?? requestedPosition, exactStoppedPosition: exact, sourceState: source)
            }
        }
        var body: [String: Any] = ["protocol": 2, "session_key": sessionKey, "client_id": clientID, "device": device,
            "output_id": chosenOutput, "track_id": chosenID, "volume": device == "local" ? 100 : Int(volume), "autoplay": true,
            "queue": Array(queue.prefix(2000)).map(\.id), "repeat_mode": repeatMode]
        if let start = startPosition { body["position"] = start }
        if device.hasPrefix("agent:") {
            lanOffer?.stop()
            lanOffer = nil
            transferStatus = "Проверяю локальную сеть…"; transferProgress = 0.03
            if let file = audio.analysisFile(chosenID) {
                let offer = NativeLanOffer()
                if let started = await offer.start(file: file, trackID: chosenID) {
                    lanOffer = offer
                    body["lan_host"] = started.host
                    body["lan_port"] = started.port
                    body["lan_token"] = started.token
                    transferStatus = "Локальная сеть найдена. Подключаю ПК…"; transferProgress = 0.06
                } else {
                    transferStatus = "Подключаю ПК через сервер…"; transferProgress = 0.06
                }
            } else {
                transferStatus = "Трек не скачан на iPhone · подключаю через сервер…"; transferProgress = 0.06
            }
        }
        try Task.checkCancellation()
        guard generation == nextGeneration, !transferCancelled else {
            lanOffer?.stop()
            lanOffer = nil
            throw CancellationError()
        }
        let started = try await api.request("/api/mini/music/transfers", method: "POST", body: body)
        guard let transferID = started["transfer_id"] as? String else { throw OwnerAPIError.invalidResponse }
        guard started["protocol"] as? Int == 2, let attemptRevision = started["revision"] as? Int else {
            await cancelServerOperation(cancellationPath(transferID, kind: .handoff))
            throw OwnerAPIError(status: 409, message: "Обновите сервер XASS для безопасной передачи звука")
        }
        defer { audio.cancelPreparedHandoff(attempt: transferID) }
        activeTransferID = transferID
        NativeDiagnostics.shared.record(operation: .musicTransfer, step: .acknowledged, target: diagnosticTarget)
        if Task.isCancelled || transferCancelled || generation != nextGeneration {
            await cancelServerOperation(cancellationPath(transferID, kind: .handoff))
            throw CancellationError()
        }
        transferStatus = device.hasPrefix("agent:") ? Self.pcConnectingText : "Подключаю устройство…"; transferProgress = 0.08
        let deadline = Date().addingTimeInterval(180)
        let startedAt = Date()
        var response = started
        var sourceStopped = false
        var targetStarted = false
        while response["status"] as? String != "ready" {
            if response["phase"] as? String == "starting", let session = response["session"] as? [String: Any],
               let exact = session["position"] as? NSNumber, exact.doubleValue.isFinite, exact.doubleValue >= 0 {
                stoppedElsewhere = exact.doubleValue
            }
            if transferCancelled || generation != nextGeneration {
                let id = activeTransferID ?? transferID
                if !id.isEmpty {
                    await cancelServerOperation("/api/mini/music/transfers/" + OwnerAPI.pathComponent(id) + "/cancel")
                }
                activeTransferID = nil
                throw CancellationError()
            }
            if response["status"] as? String == "failed" {
                transferStatus = nil; transferProgress = 0; activeTransferID = nil
                NativeDiagnostics.shared.record(operation: .musicTransfer, step: .failed, target: diagnosticTarget,
                    error: Self.transferDiagnosticError(response["error_code"] as? String))
                throw OwnerAPIError(status: 409, message: response["detail"] as? String ?? "Источник не подтвердил остановку. Переключение отменено.")
            }
            do {
                if response["phase"] as? String == "preparing", device == "local" {
                    guard let track = tracks.first(where: { $0.id == chosenID }) ?? knownTracks[chosenID] else { throw OwnerAPIError.invalidResponse }
                    let url = audio.analysisFile(chosenID) == nil ? try await ticket(chosenID) : ""
                    try await audio.prepareHandoff(try NativeAudioCommand(["action": "play", "trackId": chosenID,
                        "title": track.title, "artist": track.artist, "url": url]), attempt: transferID)
                    response = try await api.request("/api/mini/music/transfers/" + OwnerAPI.pathComponent(transferID) + "/target-ack",
                        method: "POST", body: ["session_key": sessionKey, "revision": attemptRevision, "state": "prepared"])
                }
                if response["phase"] as? String == "waiting", ownedSource, !sourceStopped {
                    suppressReports = true; audio.pause(); suppressReports = false
                    let stoppedPosition = audio.exactPosition()
                    stoppedHere = stoppedPosition
                    ownsSession = false; pendingReport = nil; sourceStopped = true
                    _ = try await api.request("/api/mini/music/transfers/" + OwnerAPI.pathComponent(transferID) + "/ack",
                        method: "POST", body: ["session_key": sessionKey, "position": stoppedPosition, "revision": attemptRevision])
                }
                if response["phase"] as? String == "starting", device == "local", !targetStarted {
                    guard let session = response["session"] as? [String: Any],
                          session["session_key"] as? String == sessionKey,
                          session["device"] as? String == "local", session["track_id"] as? Int == chosenID,
                          let track = tracks.first(where: { $0.id == chosenID }) ?? knownTracks[chosenID] else { throw OwnerAPIError.invalidResponse }
                    applySession(session); selectedDevice = "local"
                    try await audio.startPreparedHandoff(try NativeAudioCommand(["action": "play", "trackId": chosenID,
                        "title": track.title, "artist": track.artist, "position": NativeValue.number(session["position"]),
                        "session": snapshot(), "queue": NativeValue.queue(queue, currentID: chosenID), "repeat": repeatMode]), attempt: transferID)
                    targetStarted = true
                    response = try await api.request("/api/mini/music/transfers/" + OwnerAPI.pathComponent(transferID) + "/target-ack",
                        method: "POST", body: ["session_key": sessionKey, "revision": attemptRevision, "state": "playing"])
                    continue
                }
            } catch {
                if targetStarted || device == "local" { suppressReports = true; audio.pause(); suppressReports = false }
                await cancelServerOperation(cancellationPath(transferID, kind: .handoff))
                throw error
            }
            guard Date() < deadline else {
                NativeDiagnostics.shared.record(operation: .musicTransfer, step: .failed, target: diagnosticTarget, error: .timeout)
                let id = activeTransferID ?? transferID
                await cancelServerOperation("/api/mini/music/transfers/" + OwnerAPI.pathComponent(id) + "/cancel")
                activeTransferID = nil
                throw OwnerAPIError(status: 408, message: "Передача не подтверждена. Состояние другого устройства неизвестно; iPhone не возобновляет звук автоматически.")
            }
            let elapsed = Date().timeIntervalSince(startedAt)
            transferProgress = min(0.92, 0.08 + elapsed / 30)
            transferStatus = device.hasPrefix("agent:") ? Self.pcConnectingText
                : (elapsed < 8 ? "Жду остановку на текущем устройстве…" : (elapsed < 18 ? "Передаю воспроизведение…" : "Почти готово…"))
            do {
                try await Task.sleep(for: .milliseconds(650)); try Task.checkCancellation()
                response = try await api.request("/api/mini/music/transfers/" + OwnerAPI.pathComponent(transferID), method: "GET", body: nil)
            } catch {
                await cancelServerOperation(cancellationPath(transferID, kind: .handoff))
                throw error
            }
        }
        transferProgress = 1; transferStatus = "Готово"
        guard generation == nextGeneration, !transferCancelled else {
            await cancelServerOperation(cancellationPath(transferID, kind: .handoff))
            activeTransferID = nil
            throw CancellationError()
        }
        guard let session = response["session"] as? [String: Any] else {
            activeTransferID = nil
            playbackState = "error"
            error = "Сервер подтвердил переключение без сессии. Повторите воспроизведение."
            // Roll back optimistic UI that looked like success.
            await cancelServerOperation("/api/mini/music/transfers/" + OwnerAPI.pathComponent(transferID) + "/cancel")
            throw OwnerAPIError(status: 409, message: error ?? "Нет сессии после переключения")
        }
        guard session["session_key"] as? String == sessionKey,
              session["device"] as? String == device,
              session["track_id"] as? Int == chosenID else {
            // Another controller may have replaced the lease before the ready
            // receipt was read. Never apply its session or start our old track.
            activeTransferID = nil; ownsSession = false
            playbackState = "error"
            error = "Управление изменилось во время переключения. Повторите воспроизведение."
            NativeDiagnostics.shared.record(operation: .musicTransfer, step: .failed,
                target: diagnosticTarget, error: .invalidState)
            await cancelServerOperation(cancellationPath(transferID, kind: .handoff))
            throw OwnerAPIError(status: 409, message: error ?? "Подтверждение другого плеера")
        }
        if device == "local", !targetStarted {
            await cancelServerOperation(cancellationPath(transferID, kind: .handoff))
            ownsSession = false; playbackState = "paused"
            throw OwnerAPIError.invalidResponse
        }
        offlinePlayback = false; applySession(session); currentID = chosenID; error = nil
        if selectedDevice == "local" {
            guard targetStarted else { throw OwnerAPIError.invalidResponse }
            ownsSession = true
            activeTransferID = nil
        } else {
            ownsSession = false
            activeTransferID = nil
        }
        // Close route picker only after handoff actually finished.
        NativeDiagnostics.shared.record(operation: .musicTransfer, step: .completed, target: diagnosticTarget)
        transferCompleted = true; transferFailure = nil
        showRoutePicker = false
    }
    func dismissTransferFailure() { transferFailure = nil }
    func retryFailedTransfer() async throws {
        guard let failure = transferFailure, !busy else { return }
        // Explicit retry always re-enters the confirmed protocol. Never use the
        // reachability fallback, direct resume, or a force ownership claim.
        try await transfer(to: failure.target, trackID: failure.trackID,
                           startPosition: failure.position, output: failure.outputID)
    }
    func resumeAfterTransferFailure() async throws {
        guard let failure = transferFailure, !busy else { return }
        if failure.sourceState == .playingOnPhone && ownsSession && audio.state == "playing" {
            transferFailure = nil; error = nil; showRoutePicker = false; return
        }
        guard let track = knownTracks[failure.trackID] ?? tracks.first(where: { $0.id == failure.trackID }) else {
            throw OwnerAPIError(status: 404, message: "Трек недоступен")
        }
        // playLocal first obtains a server lease. A foreign audible/uncertain
        // lease requires a handoff; offline is never permission to force it.
        try await playLocal(track, startPosition: failure.position)
        transferFailure = nil; error = nil; showRoutePicker = false
    }
    private static func transferDiagnosticError(_ code: String?) -> NativeDiagnosticError {
        switch code {
        case "source_timeout": return .sourceTimeout
        case "target_timeout": return .targetTimeout
        case "source_stop_failed": return .sourceStopFailed
        case "target_start_failed": return .targetStartFailed
        case "target_unavailable": return .targetUnavailable
        case "transfer_cancelled": return .transferCancelled
        case "replaced": return .replaced
        case "agent_command_failed": return .agentCommandFailed
        default: return .invalidState
        }
    }
    /// Only called after the owner explicitly confirms that the previous player
    /// is stopped. Never infer silence from a lost network connection.
    func recoverStalePlayback() async throws {
        guard canRecoverPlayback, !busy, !canonicalSessionKey.isEmpty else { return }
        busy = true; defer { busy = false }
        NativeDiagnostics.shared.record(operation: .musicControl, step: .requested, target: .localPlayer)
        let response = try await api.request("/api/mini/music/session/recover", method: "POST", body: [
            "session_key": sessionKey, "client_id": clientID,
            "expected_source_key": canonicalSessionKey, "expected_revision": canonicalRevision, "confirm_stopped": true
        ])
        guard let session = response["session"] as? [String: Any],
              session["session_key"] as? String == sessionKey,
              session["device"] as? String == "local", session["state"] as? String == "paused" else { throw OwnerAPIError.invalidResponse }
        ownsSession = false; pendingReport = nil; suppressReports = true; audio.pause(); suppressReports = false
        selectedDevice = "local"; userPickedRoute = true; applySession(session)
        canRecoverPlayback = false; error = nil
        notice = "Прежняя сессия сброшена. Нажмите воспроизведение, чтобы продолжить здесь."
        NativeDiagnostics.shared.record(operation: .musicControl, step: .completed, target: .localPlayer)
    }
    func toggle() async throws {
        guard let id = currentID, !busy else { return }
        if let pc = pcRemoteSource {
            if playing { _ = try await control("pause", source: String(pc.dropFirst(6))); try await refreshSession() }
            else { try await resumeOnPC(pc, trackID: id) }
            return
        }
        if otherLocal { try await remoteControl(playing ? "pause" : "resume"); return }
        if selectedDevice == "local" {
            if ownsSession || offlinePlayback { playing ? audio.pause() : audio.resume() }
            else if canonicalDevice.hasPrefix("agent:") && !transferPending {
                // Request a local lease. An uncertain PC lease still requires
                // confirmed handoff; disconnection does not prove silence.
                try await playOnPhoneAfterPCLoss(trackID: id, position: pcResumePosition(id))
            }
            else { try await transfer(to: "local") }
        } else if playing { _ = try await control("pause"); try await refreshSession() }
        else { try await resumeOnPC(selectedDevice, trackID: id) }
    }
    func seek(_ value: Double) async throws {
        if let pc = pcRemoteSource {
            _ = try await control("seek", extra: ["position_sec": value], source: String(pc.dropFirst(6)))
            position = value; playbackSampleAt = Date(); playbackProjectionLimit = NativeLyricsClock.maximumProjection
            lyrics.tick(position: value, trackID: currentID); return
        }
        if otherLocal { try await remoteControl("seek", extra: ["position": value]); return }
        if selectedDevice == "local" {
            if !ownsSession && !offlinePlayback { try await transfer(to: "local", startPosition: value) }
            else { audio.seek(value) }
        } else { _ = try await control("seek", extra: ["position_sec": value]); position = value; playbackSampleAt = Date(); playbackProjectionLimit = NativeLyricsClock.maximumProjection }
    }
    func setVolume(_ value: Double) async throws {
        guard value.isFinite else { throw XASSErr.invalidCommand }
        let bounded = min(100, max(0, value))
        if let pc = pcRemoteSource { _ = try await control("volume", extra: ["volume": Int(bounded)], source: String(pc.dropFirst(6))); volume = bounded; return }
        if otherLocal { try await remoteControl("volume", extra: ["volume": Int(bounded)]); return }
        // For another iPhone this command changes XASS gain, never hardware
        // volume. Local UI uses MPVolumeView, except the explicit gain reset.
        if selectedDevice == "local" { volume = bounded; audio.handle(try NativeAudioCommand(["action": "volume", "volume": bounded])) }
        else { _ = try await control("volume", extra: ["volume": Int(bounded)]) }
        volume = bounded
    }
    func resetLocalPlaybackGain() {
        guard selectedDevice == "local", !otherLocal else { return }
        audio.resetPlaybackGain(); volume = audio.playbackGain
    }
    func step(_ direction: Int) async throws {
        if let pc = pcRemoteSource {
            if direction < 0 && position > 3 { try await seek(0); return }
            let list = queue.isEmpty ? tracks : queue
            let index = list.firstIndex { $0.id == currentID } ?? -1
            var next: LibraryTrack?
            if list.indices.contains(index + direction) { next = list[index + direction] }
            else if repeatMode == "all" { next = direction < 0 ? list.last : list.first }
            if let next = next { try await transferToPC(pc, trackID: next.id, startPosition: 0) }
            return
        }
        if otherLocal { try await remoteControl(direction < 0 ? "previous" : "next"); return }
        if selectedDevice == "local" && (ownsSession || offlinePlayback) { audio.handle(try NativeAudioCommand(["action": direction < 0 ? "previous" : "next"])); return }
        if direction < 0 && position > 3 { try await seek(0); return }
        let list = queue.isEmpty ? tracks : queue, index = (queue.isEmpty ? tracks : queue).firstIndex { $0.id == currentID } ?? -1
        let next = index + direction
        if list.indices.contains(next) { try await play(list[next], rows: list) }
        else if repeatMode == "all", let track = direction < 0 ? list.last : list.first { try await play(track, rows: list) }
    }
    private func applyNativeQueue() {
        if selectedDevice == "local" && (ownsSession || offlinePlayback), let id = currentID {
            if let command = try? NativeAudioCommand(["action": "queue", "queue": NativeValue.queue(queue, currentID: id), "repeat": repeatMode]) { audio.handle(command) }
        }
    }
    func setQueueMode(shuffled: Bool? = nil, repeatMode desiredMode: String? = nil) async throws {
        guard canEditQueue else { return }; queueSaving = true; defer { queueSaving = false }
        let nextShuffle = shuffled ?? shuffle, nextMode = desiredMode ?? repeatMode
        guard ["off", "one", "all"].contains(nextMode) else { throw XASSErr.invalidCommand }
        let original = baseQueue.isEmpty ? (queue.isEmpty ? tracks : queue) : baseQueue
        let ordered = shuffled == nil ? (queue.isEmpty ? original : queue) : nextShuffle ? original.shuffled() : original
        if !offlinePlayback, !canonicalSessionKey.isEmpty {
            _ = try await writeSession(["session_key": canonicalSessionKey, "queue": Array(ordered.prefix(2000)).map(\.id), "repeat_mode": nextMode, "takeover": false], explicit: true)
        }
        baseQueue = original; queue = ordered; shuffle = nextShuffle; repeatMode = nextMode; applyNativeQueue()
    }
    private func snapshot(state: String? = nil, position: Double? = nil) -> [String: Any] {
        var result: [String: Any] = ["session_key": sessionKey, "client_id": clientID, "device": selectedDevice,
            "takeover": false, "state": state ?? playbackState, "position": position ?? self.position,
            "share_site": shareSite, "share_discord": false, "output_id": outputID, "volume": Int(volume)]
        if let id = currentID { result["track_id"] = id }; return result
    }
    private func writeSession(_ body: [String: Any], explicit: Bool = false) async throws -> [String: Any] {
        if !explicit, let current = sessionWrite { return try await current.value }
        let previous = sessionWrite, operationID = UUID()
        let operation = Task {
            if let previous = previous { _ = try? await previous.value }
            try Task.checkCancellation()
            return try await api.request("/api/mini/music/session", method: "POST", body: body)
        }
        sessionWriteID = operationID
        sessionWrite = operation
        defer { if sessionWriteID == operationID { sessionWrite = nil } }
        return try await operation.value
    }
    private func queueReport(_ body: [String: Any]) {
        guard ownsSession, !suppressReports, !transferPending else { return }
        var value = body; value["client_id"] = clientID; value["volume"] = Int(volume); value["output_id"] = outputID
        // Sharing is a shared server setting, not a stale player heartbeat field.
        value.removeValue(forKey: "share_site"); value.removeValue(forKey: "share_discord")
        pendingReport = value
        guard reportTask == nil else { return }
        reportTask = Task { [weak self] in
            guard let self = self else { return }
            defer { self.reportTask = nil }
            while let next = self.pendingReport, self.ownsSession {
                self.pendingReport = nil
                do { _ = try await self.writeSession(next); await self.processInbox() }
                catch {
                    if let failure = error as? OwnerAPIError, failure.status == 409 {
                        self.generation = UUID(); self.ownsSession = false; self.pendingReport = nil; self.suppressReports = true
                        self.audio.pause(); let position = self.audio.exactPosition(); self.suppressReports = false
                        if failure.detail?["code"] as? String == "transfer_requested", let id = failure.detail?["transfer_id"] as? String {
                            do { _ = try await self.api.request("/api/mini/music/transfers/" + OwnerAPI.pathComponent(id) + "/ack", method: "POST", body: ["session_key": self.sessionKey, "position": position, "revision": failure.detail?["revision"] as? Int ?? 0]) }
                            catch { self.handle(error) }
                        }
                    } else if (error as? OwnerAPIError)?.status == 401 {
                        self.generation = UUID(); self.ownsSession = false; self.pendingReport = nil
                        self.suppressReports = true; self.audio.pause(); self.suppressReports = false; self.handle(error)
                    }
                    // A network outage does not kill a locally buffered track.
                }
            }
        }
    }
    private func remoteControl(_ action: String, extra: [String: Any] = [:]) async throws {
        guard !busy, !canonicalSessionKey.isEmpty else { return }; busy = true
        defer { busy = false; notice = nil; transferStatus = nil; transferProgress = 0; activeTransferID = nil; activeTransferKind = nil }
        let nextGeneration = UUID(); generation = nextGeneration; transferCancelled = false; activeTransferKind = .remoteCommand
        var body: [String: Any] = ["target_key": canonicalSessionKey, "action": action]; body.merge(extra) { _, new in new }
        let response = try await api.request("/api/mini/music/session/control", method: "POST", body: body)
        guard let id = NativeValue.identifier(response["command_id"]) else { throw OwnerAPIError.invalidResponse }
        activeTransferID = id
        transferStatus = "Команда отправлена…"; transferProgress = 0.1
        notice = nil
        let deadline = Date().addingTimeInterval(30)
        let startedAt = Date()
        while Date() < deadline {
            if transferCancelled || generation != nextGeneration {
                await cancelServerOperation("/api/mini/music/session/commands/" + OwnerAPI.pathComponent(id) + "/cancel")
                activeTransferID = nil; throw CancellationError()
            }
            let elapsed = Date().timeIntervalSince(startedAt)
            transferProgress = min(0.92, 0.1 + elapsed / 30)
            transferStatus = elapsed < 10 ? "Ожидаю подтверждение устройства…" : "Ещё жду ответ устройства…"
            let result: [String: Any]
            do {
                try await Task.sleep(for: .seconds(1)); try Task.checkCancellation()
                result = try await api.request("/api/mini/music/session/commands/" + OwnerAPI.pathComponent(id), method: "GET", body: nil)
            } catch {
                await cancelServerOperation(cancellationPath(id, kind: .remoteCommand))
                throw error
            }
            guard generation == nextGeneration, !transferCancelled else {
                await cancelServerOperation(cancellationPath(id, kind: .remoteCommand))
                throw CancellationError()
            }
            let status = result["status"] as? String ?? "pending"
            if ["completed", "complete"].contains(status) {
                transferProgress = 1; transferStatus = "Готово"; activeTransferID = nil
                try await refreshSession(); return
            }
            if ["failed", "cancelled", "expired"].contains(status) {
                activeTransferID = nil
                throw OwnerAPIError(status: 409, message: result["error"] as? String ?? "Устройство не выполнило команду. Откройте XASS на нём и повторите.")
            }
        }
        await cancelServerOperation(cancellationPath(id, kind: .remoteCommand))
        activeTransferID = nil
        throw OwnerAPIError(status: 408, message: "Устройство не ответило. iOS не позволяет удалённо запустить приостановленное приложение: откройте XASS на нужном iPhone.")
    }
    private func processInbox() async {
        guard authorized, !inboxBusy, !offlinePlayback, !transferPending else { return }; inboxBusy = true; defer { inboxBusy = false }
        let inboxGeneration = generation
        do {
            let response = try await api.request("/api/mini/music/session/commands?session_key=" + OwnerAPI.pathComponent(sessionKey), method: "GET", body: nil)
            for command in response["commands"] as? [[String: Any]] ?? [] {
                guard inboxGeneration == generation, !transferPending else { return }
                guard let id = NativeValue.identifier(command["id"]), let action = command["action"] as? String else { continue }
                let ack: [String: Any]
                if let cached = acknowledgedCommands[id] { ack = cached }
                else {
                    guard NativeValue.number(command["expires_at"]) > Date().timeIntervalSince1970 else { continue }
                    if !audio.hasPlayableItem || selectedDevice != "local" || !ownsSession {
                        ack = ["session_key": sessionKey, "ok": false, "state": "stopped", "position": audio.exactPosition(), "error": "На этом iPhone нет активного трека. Откройте XASS и выберите воспроизведение."]
                    } else {
                        do {
                            var body: [String: Any] = ["action": action]
                            if let value = command["position"] { body["position"] = value }; if let value = command["volume"] { body["volume"] = value }
                            let value = try NativeAudioCommand(body)
                            if action == "seek" { await audio.seekConfirmed(value.position) }
                            else { audio.handle(value) }
                            if action == "volume" { volume = value.volume }
                            ack = ["session_key": sessionKey, "ok": audio.state != "error", "state": audio.state, "position": audio.exactPosition()]
                            // Always ACK before aborting on generation/transfer change — else seek/pause/next repeats.
                            if inboxGeneration != generation || transferPending || !ownsSession {
                                acknowledgedCommands[id] = ack
                                _ = try? await api.request("/api/mini/music/session/commands/" + OwnerAPI.pathComponent(id) + "/ack", method: "POST", body: ack)
                                return
                            }
                        } catch { ack = ["session_key": sessionKey, "ok": false, "state": audio.state, "position": audio.exactPosition(), "error": "Некорректная команда отклонена"] }
                    }
                    acknowledgedCommands[id] = ack
                    if acknowledgedCommands.count > 128, let oldest = acknowledgedCommands.keys.first { acknowledgedCommands.removeValue(forKey: oldest) }
                }
                _ = try await api.request("/api/mini/music/session/commands/" + OwnerAPI.pathComponent(id) + "/ack", method: "POST", body: ack)
            }
        } catch { if (error as? OwnerAPIError)?.status == 401 { authorized = false } }
    }
    private func waitForActionForeground() async throws {
        for _ in 0..<12 { if canSendActions() { return }; try await Task.sleep(for: .milliseconds(80)) }
        throw OwnerAPIError(status: 0, message: "Вернитесь в XASS и повторите подтверждение. Команда не отправлена.")
    }
    func setSharing(_ desired: Bool) async throws {
        guard !shareSaving, let id = currentID else { return }; shareSaving = true; defer { shareSaving = false }
        let state = try await api.request("/api/mini/music/session", method: "GET", body: nil)
        var body = state["session"] as? [String: Any] ?? [:]
        guard body["track_id"] as? Int == id, let key = body["session_key"] as? String, !key.isEmpty else { throw OwnerAPIError(status: 409, message: "Воспроизведение изменилось. Обновите плеер и повторите.") }
        body = ["session_key": key, "share_site": desired, "takeover": false]
        _ = try await writeSession(body, explicit: true); shareSite = desired
        if ownsSession && selectedDevice == "local" { audio.handle(try NativeAudioCommand(["action": "session", "session": snapshot()])) }
    }
    func control(_ action: String, extra: [String: Any] = [:], source: String? = nil, ackDeadline: TimeInterval = 25, abandonable: Bool = false) async throws -> [String: Any] {
        let name = source ?? (selectedDevice.hasPrefix("agent:") ? String(selectedDevice.dropFirst(6)) : "")
        guard !name.isEmpty else { throw OwnerAPIError(status: 400, message: "Выберите компьютер") }
        var body: [String: Any] = ["source_name": name, "action": action, "output_id": outputID, "position_sec": position, "volume": Int(volume)]
        body.merge(extra) { _, new in new }
        let started = try await api.request("/api/mini/music/control", method: "POST", body: body)
        guard let id = started["command_id"] as? Int else { throw OwnerAPIError.invalidResponse }
        let deadline = Date().addingTimeInterval(ackDeadline)
        while Date() < deadline {
            if abandonable && pcWaitAbandoned { throw CancellationError() }
            let status = try await api.request("/api/mini/music/control/\(id)", method: "GET", body: nil)
            let result = status["result"] as? [String: Any] ?? [:]
            if status["status"] as? String == "completed" {
                if result["ok"] as? Bool == false { throw OwnerAPIError(status: 409, message: result["message"] as? String ?? "Агент не выполнил команду") }
                return result["details"] as? [String: Any] ?? [:]
            }
            if ["failed", "cancelled"].contains(status["status"] as? String ?? "") { throw OwnerAPIError(status: 409, message: result["message"] as? String ?? "Команда не выполнена") }
            try await Task.sleep(for: .milliseconds(700)); try Task.checkCancellation()
            if abandonable && pcWaitAbandoned { throw CancellationError() }
        }
        throw OwnerAPIError(status: 408, message: "ПК не ответил вовремя. Проверьте агент.")
    }
    func loadOutputs(source: String) async throws {
        let requestID = UUID(); outputRequest = requestID; outputs = []
        let result = try await control("outputs", source: source)
        guard requestID == outputRequest else { return }
        outputs = (result["outputs"] as? [[String: Any]] ?? []).compactMap(PlayerOutput.init)
    }
    func favorite(_ track: LibraryTrack) async throws {
        let result = try await api.request("/api/mini/music/tracks/\(track.id)", method: "PATCH", body: ["favorite": !resolvedTrack(track).favorite])
        if let value = result["track"] as? [String: Any], let updated = LibraryTrack(value) {
            objectWillChange.send()
            knownTracks[updated.id] = updated
            if let index = tracks.firstIndex(where: { $0.id == updated.id }) { tracks[index] = updated }
            if let index = queue.firstIndex(where: { $0.id == updated.id }) { queue[index] = updated }
            if let index = baseQueue.firstIndex(where: { $0.id == updated.id }) { baseQueue[index] = updated }
        }
    }
    func savePlaylist(id: Int?, name: String, trackIDs: [Int]) async throws {
        let result = try await api.request("/api/mini/music/playlists" + (id.map { "/\($0)" } ?? ""), method: id == nil ? "POST" : "PUT", body: ["name": name.trimmingCharacters(in: .whitespacesAndNewlines), "track_ids": trackIDs])
        if let value = result["playlist"] as? [String: Any], let playlist = LibraryPlaylist(value) { playlists.removeAll { $0.id == playlist.id }; playlists.insert(playlist, at: 0) }
    }
    func deletePlaylist(_ playlist: LibraryPlaylist) async throws {
        _ = try await api.request("/api/mini/music/playlists/\(playlist.id)", method: "DELETE", body: nil); playlists.removeAll { $0.id == playlist.id }
    }
    func deleteTrack(_ track: LibraryTrack) async throws {
        _ = try await api.request("/api/mini/music/tracks/\(track.id)", method: "DELETE", body: nil)
        tracks.removeAll { $0.id == track.id }; queue.removeAll { $0.id == track.id }; baseQueue.removeAll { $0.id == track.id }; knownTracks.removeValue(forKey: track.id)
        for index in playlists.indices { playlists[index].trackIDs.removeAll { $0 == track.id } }
        applyNativeQueue()
        if currentID == track.id && ownsSession { audio.stop(); ownsSession = false; currentID = nil }
    }
    func download(_ track: LibraryTrack) async throws {
        var body: [String: Any] = ["action": "download", "trackId": track.id, "url": "", "title": track.title, "artist": track.artist]
        if !audio.cachedTracks.contains(where: { $0.id == track.id }) {
            let ticket = try await downloadTicket(track.id)
            body["url"] = ticket.url; body["downloadExpiresAt"] = ticket.expiresAt.timeIntervalSince1970
        }
        audio.handle(try NativeAudioCommand(body))
    }
    func importMusicFiles(_ urls: [URL]) {
        guard !isMusicImporting else { return }
        guard !urls.isEmpty, urls.count <= NativeMusicImportPolicy.maximumSelection else {
            error = "Выберите от 1 до \(NativeMusicImportPolicy.maximumSelection) файлов за один импорт."; return
        }
        var seen = Set<URL>()
        let files = urls.filter { seen.insert($0.standardizedFileURL).inserted }
        let selection = NativeMusicImportSelection(files)
        NativeDiagnostics.shared.record(operation: .upload, step: .requested, target: .localPlayer)
        musicImportResults = []; notice = nil; error = nil
        musicImport = NativeMusicImportProgress(fileName: files[0].lastPathComponent, index: 1, total: files.count, completed: 0, failed: 0, phase: .preparing, fraction: 0)
        musicImportTask = Task { [weak self] in
            guard let self = self else { selection.close(); return }
            defer { selection.close(); self.musicImport = nil; self.musicImportTask = nil; self.uploadName = nil }
            for (index, url) in files.enumerated() {
                if Task.isCancelled {
                    self.appendUnattempted(Array(files.dropFirst(index)), message: "Не отправлен: импорт остановлен."); break
                }
                self.updateMusicImport(url.lastPathComponent, index: index + 1, total: files.count, phase: .preparing, fraction: 0)
                do {
                    let summary = try await self.uploadOne(url)
                    self.musicImportResults.append(NativeMusicImportResult(fileName: url.lastPathComponent, outcome: .imported, message: summary))
                } catch {
                    let pending = error is NativeMusicImportPending
                    let cancelled = error is CancellationError
                    let message = pending ? error.localizedDescription : NativeMusicImportPolicy.message(error)
                    self.musicImportResults.append(NativeMusicImportResult(fileName: url.lastPathComponent, outcome: pending ? .processing : cancelled ? .cancelled : .failed, message: message))
                    NativeDiagnostics.shared.record(operation: .upload, step: cancelled ? .cancelled : pending ? .waiting : .failed,
                        error: cancelled ? .cancelled : error is URLError ? .network : .unknown)
                    if !cancelled { self.error = message }
                    if let apiError = error as? OwnerAPIError, apiError.status == 401 { self.authorized = false; self.showLogin = true }
                    if pending || NativeMusicImportPolicy.abortsBatch(error) {
                        self.appendUnattempted(Array(files.dropFirst(index + 1)), message: "Не отправлен: сначала проверьте связь или состояние предыдущей загрузки."); break
                    }
                }
            }
            let completed = self.musicImportResults.filter { $0.outcome == .imported }.count
            let failed = self.musicImportResults.filter { $0.outcome == .failed }.count
            let remaining = self.musicImportResults.count - completed - failed
            self.notice = "Импорт: обработано \(completed), ошибок \(failed), не завершено \(remaining). Уже добавленная музыка сохранена."
        }
    }
    func cancelMusicImport() { musicImportTask?.cancel() }
    private func appendUnattempted(_ urls: [URL], message: String) {
        musicImportResults += urls.map { NativeMusicImportResult(fileName: $0.lastPathComponent, outcome: .notAttempted, message: message) }
    }
    private func updateMusicImport(_ name: String, index: Int? = nil, total: Int? = nil, phase: NativeMusicImportPhase, fraction: Double) {
        guard let current = musicImport else { return }
        musicImport = NativeMusicImportProgress(fileName: name, index: index ?? current.index, total: total ?? current.total,
            completed: musicImportResults.filter { $0.outcome == .imported }.count,
            failed: musicImportResults.filter { $0.outcome == .failed }.count, phase: phase, fraction: min(1, max(0, fraction)))
    }
    func upload(_ url: URL) async throws {
        guard !isMusicImporting else { throw OwnerAPIError(status: 409, message: "Дождитесь текущего импорта или отмените его.") }
        standaloneUpload = true; defer { standaloneUpload = false }
        notice = try await uploadOne(url)
    }
    private func uploadOne(_ url: URL) async throws -> String {
        uploadName = url.lastPathComponent; uploadProgress = 0; defer { uploadName = nil }
        NativeDiagnostics.shared.record(operation: .upload, step: .started, target: .localPlayer)
        let file = try await NativeMusicImportFile.stage(url, fileLimit: maxUpload, archiveLimit: maxArchiveUpload)
        var uploadPath: String?
        var finishing = false
        do {
            try Task.checkCancellation()
            NativeDiagnostics.shared.record(operation: .upload, step: .acknowledged, target: .localPlayer, byteCount: file.size)
            let started = try await api.request("/api/mini/music/uploads", method: "POST", body: ["filename": file.name, "size": file.size])
            guard let id = started["upload_id"] as? String, id.range(of: #"^[A-Za-z0-9_-]{1,128}$"#, options: .regularExpression) != nil else { throw OwnerAPIError.invalidResponse }
            let path = "/api/mini/music/uploads/" + OwnerAPI.pathComponent(id); uploadPath = path
            guard var offset = NativeMusicImportPolicy.integer(started["offset"]), offset <= file.size else { throw OwnerAPIError.invalidResponse }
            let chunk: Int
            if let raw = started["chunk_bytes"] {
                guard let value = NativeMusicImportPolicy.integer(raw) else { throw OwnerAPIError.invalidResponse }
                chunk = value
            } else { chunk = NativeMusicImportPolicy.chunkBytes }
            guard chunk > 0, chunk <= NativeMusicImportPolicy.chunkBytes else { throw OwnerAPIError.invalidResponse }
            while offset < file.size {
                try Task.checkCancellation()
                updateMusicImport(file.name, phase: .uploading, fraction: Double(offset) / Double(file.size))
                let data = try await file.read(offset: offset, count: min(chunk, file.size - offset))
                let reply = try await api.request(path, method: "PUT", body: ["offset": offset, "data": data.base64EncodedString()])
                guard let next = NativeMusicImportPolicy.integer(reply["offset"]), next == offset + data.count else { throw OwnerAPIError.invalidResponse }
                offset = next; uploadProgress = Double(offset) / Double(file.size)
                updateMusicImport(file.name, phase: .uploading, fraction: uploadProgress)
            }
            try Task.checkCancellation()
            finishing = true; updateMusicImport(file.name, phase: .finishing, fraction: 1)
            let result = try await finishMusicUpload(path, archive: file.isArchive)
            let message = try applyMusicImportReceipt(result)
            await file.close()
            NativeDiagnostics.shared.record(operation: .upload, step: .completed, byteCount: file.size)
            return message
        } catch {
            await file.close()
            if error is NativeMusicImportPending { throw error }
            if let path = uploadPath {
                if finishing {
                    // A timed-out/cancelled mutation may already have committed. Never erase a live ZIP worker.
                    let check = Task { try await api.request(path, method: "GET", body: nil) }
                    let status = try? await check.value
                    if let status = status, status["status"] as? String == "completed" { return try applyMusicImportReceipt(status) }
                    if let state = status?["status"] as? String, ["uploading", "ready_to_finish", "failed"].contains(state) {
                        await cancelServerOperation(path, method: "DELETE")
                    } else {
                        throw NativeMusicImportPending()
                    }
                } else { await cancelServerOperation(path, method: "DELETE") }
            }
            throw error
        }
    }
    private func finishMusicUpload(_ path: String, archive: Bool) async throws -> [String: Any] {
        var response = try await api.request(path + "/finish", method: "POST", body: archive ? ["async": true] : nil)
        let deadline = Date().addingTimeInterval(600)
        if response["status"] as? String == "processing" { NativeDiagnostics.shared.record(operation: .upload, step: .waiting) }
        while response["status"] as? String == "processing" || response["status"] as? String == "ready_to_finish" {
            if Task.isCancelled { throw NativeMusicImportPending() }
            guard Date() < deadline else { throw NativeMusicImportPending() }
            do {
                try await Task.sleep(for: .seconds(min(5, max(1, NativeMusicImportPolicy.integer(response["retry_after"]) ?? 2))))
                response = try await api.request(path, method: "GET", body: nil)
            } catch { throw NativeMusicImportPending() }
            if response["status"] as? String == "ready_to_finish" { response = try await api.request(path + "/finish", method: "POST", body: ["async": true]) }
        }
        if response["status"] as? String == "failed" {
            throw OwnerAPIError(status: 422, message: "Сервер не смог обработать файл. Проверьте ZIP и повторите импорт.")
        }
        return response
    }
    private func applyMusicImportReceipt(_ result: [String: Any]) throws -> String {
        let archive = result["archive"] as? Bool == true
        var imported: [LibraryTrack] = []
        if let value = result["track"] as? [String: Any], let track = LibraryTrack(value) { imported = [track] }
        else if archive, let values = result["tracks"] as? [[String: Any]] {
            imported = values.compactMap(LibraryTrack.init)
            guard imported.count == values.count else { throw OwnerAPIError.invalidResponse }
        } else { throw OwnerAPIError.invalidResponse }
        let ids = Set(imported.map(\.id)); tracks.removeAll { ids.contains($0.id) }; tracks.insert(contentsOf: imported, at: 0); remember(imported)
        guard archive else { return "Трек добавлен в библиотеку" }
        let failures = result["errors"] as? [String] ?? []
        let detail = failures.first.map { " " + String($0.replacingOccurrences(of: "\n", with: " ").prefix(160)) } ?? ""
        let summary = "Добавлено: \(NativeMusicImportPolicy.integer(result["added"]) ?? 0), дубликатов: \(NativeMusicImportPolicy.integer(result["duplicates"]) ?? 0), восстановлено: \(NativeMusicImportPolicy.integer(result["restored"]) ?? 0), пропущено: \(NativeMusicImportPolicy.integer(result["skipped"]) ?? 0), ошибок: \(failures.count)." + detail
        guard !imported.isEmpty else { throw OwnerAPIError(status: 422, message: "В архиве нет успешно обработанных аудиофайлов. " + summary) }
        return (failures.isEmpty ? "Архив обработан. " : "Архив обработан частично. ") + summary
    }
    func enroll(pairInput: String) async throws {
        guard !busy else { return }; busy = true; confirmationActivity?(true)
        defer { busy = false; confirmationActivity?(false) }
        try await authorization.enroll(pairInput: pairInput, deviceName: UIDevice.current.name)
        exchangeIdentity = nil
        showEnrollment = false; await refresh(); notice = "Этот iPhone привязан для защищённого управления"
    }
    func deviceCommand(_ device: NativeDevice, command: String) async throws {
        guard !busy else { return }; busy = true; confirmationActivity?(true)
        defer { busy = false; confirmationActivity?(false) }
        guard enrolled else { throw OwnerAPIError(status: 428, message: "Привяжите ключ iPhone для защищённых команд ПК.") }
        var payload: [String: Any] = [:]; if ["reboot", "shutdown"].contains(command) { payload["delay_sec"] = 0 }
        let proof = try await authorization.proof(purpose: "agent:\(command):\(device.name)", binding: ["source_id": device.id, "command": command, "payload": payload], reason: "Подтвердить действие с ПК \(device.name)")
        try await waitForActionForeground()
        _ = try await api.request("/api/mini/agents/" + OwnerAPI.pathComponent(device.name) + "/commands", method: "POST", body: ["command": command, "payload": payload, "action_proof": proof])
        notice = "Команда отправлена агенту. Выполнение зависит от подключения ПК."
    }
    func detach(_ device: NativeDevice) async throws {
        guard !busy else { return }; busy = true; confirmationActivity?(true)
        defer { busy = false; confirmationActivity?(false) }
        guard enrolled else { throw OwnerAPIError(status: 428, message: "Привяжите ключ iPhone для безопасной отвязки ПК.") }
        let proof = try await authorization.proof(purpose: "agent:detach:\(device.id):\(device.name)", binding: ["source_id": device.id, "confirm_name": device.name], reason: "Отвязать ПК \(device.name) от XASS")
        try await waitForActionForeground()
        _ = try await api.request("/api/mini/agents/" + OwnerAPI.pathComponent(device.name), method: "DELETE", body: ["source_id": device.id, "confirm_name": device.name, "action_proof": proof])
        devices.removeAll { $0.id == device.id }; notice = "ПК отвязан. Архивы на сервере сохранены."
    }
    func freeServerCopy(trackID: Int, source: String, sha256: String) async throws {
        guard !busy else { return }; busy = true; confirmationActivity?(true)
        defer { busy = false; confirmationActivity?(false) }
        guard enrolled else { throw OwnerAPIError(status: 428, message: "Привяжите защищённый ключ iPhone перед удалением серверной копии.") }
        let proof = try await authorization.proof(purpose: "music:evict:\(trackID):\(sha256)", binding: ["source_name": source, "sha256": sha256], reason: "Освободить копию музыки на сервере XASS")
        try await waitForActionForeground()
        _ = try await api.request("/api/mini/music/storage/\(trackID)/free-server-copy", method: "POST", body: ["source_name": source, "sha256": sha256, "confirm": "FREE SERVER COPY", "action_proof": proof])
        notice = "Серверная копия освобождена. Проверенная музыка хранится на выбранном ПК."
    }
}

/// One-shot resume guard for `withinPCDeadline` (main-actor only).
private final class NativeDeadlineGate {
    private var done = false
    func claim() -> Bool { if done { return false }; done = true; return true }
}

struct NativePCUnreachable: LocalizedError {
    var errorDescription: String? { "ПК не ответил вовремя" }
}
