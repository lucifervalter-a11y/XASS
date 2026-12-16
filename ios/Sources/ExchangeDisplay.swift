import Foundation
import Combine
import UIKit

/// One local pair per origin. A different owner or enrollment must use a
/// fresh, manually confirmed room. No hint or key is sent to diagnostics.
struct ExchangePair: Codable {
    let identity: String
    let secret: Data

    static func name(_ origin: ServerOrigin) -> String { "exchange-pair-" + origin.namespace }

    static func identity(origin: ServerOrigin, owner: Int, enrollment: String) -> String? {
        guard owner > 0, !enrollment.isEmpty, enrollment.utf8.count <= 160 else { return nil }
        return XAIPSBytes.digest(Data("\(origin.namespace)|\(owner)|\(enrollment)".utf8))
    }
    static func load(origin: ServerOrigin, identity: String) -> Data? {
        guard let data = SecureStore.load(name(origin)),
              let record = try? JSONDecoder().decode(Self.self, from: data),
              record.identity == identity, record.secret.count == 32 else { return nil }
        return record.secret
    }
    static func save(origin: ServerOrigin, identity: String, secret: Data) throws {
        guard secret.count == 32 else { throw XAIPSError.invalid }
        let data = try JSONEncoder().encode(Self(identity: identity, secret: secret))
        try SecureStore.save(data, name: name(origin), onlyWhenUnlocked: true)
    }
}

/// All sharing is foreground only. A request never starts video or allocates
/// a peer connection. The locally selected direction is not controlled by SDP.
@MainActor final class ExchangeDisplay: ObservableObject {
    enum Phase: Equatable {
        case idle, requesting, requested, invited, waiting, watchingOffer
        case negotiating, permission, prepared, viewing, presenting
    }
    @Published private(set) var phase: Phase = .idle
    @Published private(set) var notice: String?
    @Published private(set) var supported = false
    @Published private(set) var surface: UIView?
    private var video: XASSExchangeVideo?
    private var timer: Task<Void, Never>?
    private let timeout: Duration
    init(timeout: Duration = .seconds(45)) { self.timeout = timeout }
    private var id = ""
    private var sending = false
    private var answerReceived = false
    private var sentDescription = false
    var foreground: () -> Bool = { UIApplication.shared.applicationState == .active }
    var send: ((String, [String: Any]) throws -> Void)?
    func capability(_ supported: Bool) { self.supported = supported }

    nonisolated static func valid(_ sdp: String, offer: Bool) -> Bool {
        guard sdp.utf8.count <= 24_000, sdp.utf8.allSatisfy({
            (32...126).contains($0) || $0 == 9 || $0 == 10 || $0 == 13
        }) else { return false }
        let lines = sdp.components(separatedBy: .newlines).filter { !$0.isEmpty }
        let media = lines.filter { $0.hasPrefix("m=") }
        let directions = lines.filter { ["a=recvonly","a=sendonly","a=sendrecv","a=inactive"].contains($0) }
        return lines.first == "v=0" && media.count == 1 && media[0].hasPrefix("m=video ")
            && media[0].contains(" UDP/TLS/RTP/SAVPF ")
            && directions == [offer ? "a=sendonly" : "a=recvonly"]
            && lines.contains { $0.hasPrefix("a=fingerprint:sha-256 ") }
            && lines.contains { $0.hasPrefix("a=candidate:") }
    }

    private func arm(_ next: Phase, id: String) {
        self.id = id
        notice = nil; phase = next
        timer?.cancel()
        let duration = timeout
        timer = Task { [weak self] in
            do { try await Task.sleep(for: duration) } catch { return }
            if self?.id == id { self?.stop("Время ожидания истекло. Подключитесь к одной сети Wi-Fi.") }
        }
    }
    private func nextID() -> String { withUnsafeBytes(of: UUID().uuid) { XAIPSBytes.encode(Data($0)) } }

    private func emit(_ kind: String, sdp: String? = nil) {
        var payload = ["id": id]
        if let sdp { payload["sdp"] = sdp }
        do {
            guard let send else { throw XAIPSError.inactive }
            try send(kind, payload)
        } catch { stop("Не удалось передать запрос. Повторите после отправки файла.", notify: false) }
    }

    func request() {
        guard supported, phase == .idle, foreground() else { return }
        arm(.requesting, id: nextID())
        emit("screen-request")
    }
    func offer() {
        guard supported, (phase == .idle || phase == .requested), foreground() else { return }
        arm(.waiting, id: nextID())
        sending = true
        emit("screen-invite")
    }
    func watch() {
        guard phase == .invited, foreground() else { return }
        phase = .watchingOffer
        emit("screen-watch")
    }
    func beginFrames() {
        guard phase == .prepared, foreground() else { return }
        video?.confirmFrames()
    }

    func receive(_ kind: String, id: String, sdp: String?) {
        guard supported else {
            if kind == "screen-invite" || kind == "screen-request" { try? send?("screen-end", ["id":id]) }
            return
        }
        if kind == "screen-invite" || kind == "screen-request" {
            let invite = kind == "screen-invite"
            guard foreground(), phase == .idle || (invite && phase == .requesting) else {
                try? send?("screen-end", ["id":id]); return
            }
            arm(invite ? .invited : .requested, id: id)
            return
        }
        guard self.id == id, phase != .idle else { return }
        if kind == "screen-end" { stop("Показ завершён на другом устройстве.", notify: false); return }
        guard foreground() else { stop(); return }
        switch kind {
        case "screen-watch" where phase == .waiting && sending:
            makeSession().startPresenting()
        case "screen-offer" where phase == .watchingOffer && !sending:
            guard let sdp, Self.valid(sdp, offer: true) else { stop("Неподдерживаемый видеопоток."); return }
            makeSession().watch(sdp)
        case "screen-answer" where phase == .negotiating && sending && sentDescription && !answerReceived:
            guard let sdp, Self.valid(sdp, offer: false) else { stop("Неподдерживаемый ответ."); return }
            answerReceived = true
            video?.answer(sdp)
        default: stop("Показ прерван. Запросите его заново.")
        }
    }

    private func makeSession() -> XASSExchangeVideo {
        phase = .negotiating
        let peer = XASSExchangeVideo()
        video = peer
        peer.signal = { [weak self, weak peer] kind, value in
            guard let self, let peer, self.video === peer else { return }
            let expected = self.sending ? "screen-offer" : "screen-answer"
            guard kind == expected, !self.sentDescription, self.foreground(),
                  Self.valid(value, offer: self.sending) else {
                self.stop("Не удалось открыть прямое соединение."); return
            }
            self.sentDescription = true
            self.emit(kind, sdp: value)
        }
        peer.stateChanged = { [weak self, weak peer] state in
            guard let self, let peer, self.video === peer else { return }
            switch state {
            case "watching" where !self.sending:
                self.surface = peer.surface
                self.phase = .viewing
                self.timer?.cancel()
            case "permission": self.phase = .permission
            case "prepared": self.phase = .prepared
            case "presenting" where self.sending:
                self.phase = .presenting
                self.timer?.cancel()
            default: self.stop("Показ недоступен. Проверьте согласие и общую сеть Wi-Fi.")
            }
        }
        return peer
    }

    func stop(_ message: String? = nil, notify: Bool = true) {
        timer?.cancel(); timer = nil
        let previous = id
        id = ""; phase = .idle
        video?.stop(); video = nil; surface = nil
        answerReceived = false; sending = false; sentDescription = false
        if notify && !previous.isEmpty { try? send?("screen-end", ["id":previous]) }
        notice = message
    }
    func inactive(background: Bool) {
        // A system consent sheet may briefly make the app inactive; no
        // samples can leave until the subsequent explicit Begin button.
        if !background && (phase == .permission || phase == .prepared) { return }
        if phase != .idle { stop("Показ остановлен для конфиденциальности.") }
    }
}
