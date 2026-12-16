import Foundation
import SwiftUI
import UniformTypeIdentifiers

@MainActor final class NativeExchange: ObservableObject {
    enum Phase { case start, loading, waiting, comparing, connected }
    struct Message: Identifiable {
        let id = UUID()
        let text: String
        let outgoing: Bool
    }
    struct FileItem {
        enum Step { case sentOffer, offered, sending, receiving, awaitingHash, received, done }
        let id: String
        let name: String
        let digest: String
        let length: Int
        var offset = 0
        var step: Step
        var description: String {
            switch step {
            case .sentOffer: return "Ждём разрешения"
            case .offered: return "Входящий файл"
            case .sending: return "Отправляем"
            case .receiving: return "Получаем"
            case .awaitingHash: return "Проверка у получателя"
            case .received: return "Проверено · сохраните файл"
            case .done: return "Доставлено и проверено"
            }
        }
    }
    @Published private(set) var stage = Phase.start
    @Published private(set) var room = ""
    @Published private(set) var code = ""
    @Published private(set) var accepted = false
    @Published private(set) var messages: [Message] = []
    @Published private(set) var file: FileItem?
    @Published var note: String?
    @Published var selectingFile = false
    @Published var savingFile = false

    private let api: OwnerService
    private var auth: [String: Any] = [:]
    private var cipher: XAIPSCipher?
    private var remoteKey = ""
    private var receiverVerified = false
    private var confirmed = false
    private var queue: [([String: Any], String)] = []
    private var ack = 0
    // Keep the growing buffer outside @Published so each chunk doesn't force
    // another full copy or expose an unverified partial file to the UI.
    private var buffer = Data()
    var download: Data? { file?.step == .received ? buffer : nil }
    private var job: Task<Void, Never>?
    private var epoch = UUID()
    private static let chunk = 49152
    private static let limit = 32 * 1024 * 1024
    init(api: OwnerService) { self.api = api }

    func connect(input: String? = nil) {
        guard stage == .start else { return }
        let value = input?.uppercased().filter { !$0.isWhitespace && $0 != "-" }
        if let value, value.range(of: #"^[2-9A-HJ-NP-Z]{10}$"#, options: .regularExpression) == nil {
            note = "Введите 10 символов с экрана первого устройства."; return
        }
        note = nil; stage = .loading
        let marker = UUID()
        epoch = marker
        job = Task { [weak self] in
            guard let self else { return }
            do {
                let identity = XAIPSIdentity()
                let path = "/api/mini/link/" + (value == nil ? "create" : "join")
                var body = ["key": identity.key]
                if let value { body["room"] = value }
                let reply = try await api.request(path, method: "POST", body: body)
                guard let room = reply["room"] as? String, room.count == 10,
                      value == nil || value == room, let ticket = reply["ticket"] as? String,
                      ticket.utf8.count == 43 else { throw XAIPSError.invalid }
                if epoch != marker || Task.isCancelled {
                    try? await leave(["room": room, "ticket": ticket])
                    return
                }
                auth = ["room": room, "ticket": ticket]
                self.room = room
                stage = .waiting
                try pair(identity, key: reply["key"] as? String, creator: value == nil)
                try await poll(identity, creator: value == nil, marker: marker)
            } catch {
                if epoch == marker { close(error.localizedDescription) }
            }
        }
    }

    private func pair(_ identity: XAIPSIdentity, key: String?, creator: Bool) throws {
        guard let key else {
            if cipher != nil { throw XAIPSError.invalid }
            return
        }
        if let _ = cipher {
            guard key == remoteKey else { throw XAIPSError.invalid }
            return
        }
        cipher = try identity.pair(room: room, other: key, creator: creator)
        remoteKey = key
        code = cipher?.verification ?? ""
        stage = .comparing
    }

    private func poll(_ identity: XAIPSIdentity, creator: Bool, marker: UUID) async throws {
        var failures = 0
        while epoch == marker && !Task.isCancelled {
            var body = auth
            body["cursor"] = cipher?.received ?? 0
            let first = queue.first
            if let first { body.merge(first.0) { _, rhs in rhs } }
            let reply: [String: Any]
            do {
                reply = try await api.request("/api/mini/link/exchange", method: "POST", body: body)
            } catch {
                guard epoch == marker, !Task.isCancelled else { return }
                if let failure = error as? OwnerAPIError, failure.status < 500 && failure.status != 408 {
                    throw failure
                }
                failures += 1
                guard failures <= 5, error is URLError || error is OwnerAPIError else { throw error }
                note = "Связь прервалась. Повторяем подключение…"
                try await Task.sleep(nanoseconds: UInt64(min(8, 1 << (failures - 1))) * 1_000_000_000)
                continue
            }
            guard epoch == marker, !Task.isCancelled else { return }
            if failures != 0 { note = nil; failures = 0 }
            try pair(identity, key: reply["key"] as? String, creator: creator)
            guard let packets = reply["packets"] as? [[String: Any]], packets.count <= 4,
                  let receipt = reply["ack"] as? Int else { throw XAIPSError.invalid }
            if receipt != ack {
                guard let first, receipt == ack + 1, receipt == first.0["seq"] as? Int else {
                    throw XAIPSError.invalid
                }
                ack = receipt
                queue.removeFirst()
                if first.1 == "verified" { confirmed = true; ready() }
            }
            for packet in packets {
                guard let cipher else { throw XAIPSError.invalid }
                try receive(cipher.open(packet))
            }
            if queue.isEmpty, file?.step == .sending { try appendChunk() }
            let idle: UInt64 = stage == .connected ? 500 : 1000
            let delay: UInt64 = !packets.isEmpty ? 0 : queue.isEmpty ? idle : (first?.0["seq"] as? Int == ack ? 0 : 80)
            if delay > 0 { try await Task.sleep(nanoseconds: delay * 1_000_000) }
        }
    }

    private func ready() {
        if confirmed && receiverVerified { stage = .connected }
    }

    private func enqueue(_ type: String, _ body: [String: Any] = [:]) throws {
        guard let cipher, queue.count < 16 else { throw XAIPSError.invalid }
        var message = body
        message["type"] = type
        queue.append((try cipher.seal(message), type))
    }

    func verify() {
        guard stage == .comparing, !accepted else { return }
        accepted = true
        do { try enqueue("verified") } catch { close(error.localizedDescription) }
    }

    func sendText(_ text: String) -> Bool {
        let value = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard stage == .connected, !value.isEmpty else { return false }
        guard value.utf16.count <= 4000, queue.count < 10 else {
            note = "До 4000 символов. Дождитесь отправки предыдущих сообщений."; return false
        }
        do {
            try enqueue("text", ["value": value])
            append(value, outgoing: true)
            return true
        } catch { close(error.localizedDescription); return false }
    }

    private func append(_ text: String, outgoing: Bool) {
        messages.append(Message(text: text, outgoing: outgoing))
        if messages.count > 100 { messages.removeFirst() }
    }

    private func receive(_ message: [String: Any]) throws {
        guard let type = message["type"] as? String else { throw XAIPSError.invalid }
        if type == "verified", !receiverVerified {
            receiverVerified = true; ready(); return
        }
        guard stage == .connected else { throw XAIPSError.invalid }
        if type == "text", let value = message["value"] as? String, value.utf16.count <= 4000 {
            append(value, outgoing: false); return
        }
        guard let id = message["id"] as? String, id.utf8.count == 22,
              id.range(of: #"^[a-zA-Z0-9_-]+$"#, options: .regularExpression) != nil else { throw XAIPSError.invalid }
        if type == "screen-invite" {
            try enqueue("screen-end", ["id": id])
            note = "Для просмотра экрана используйте «Обмен» в веб-приложении."; return
        }
        if type == "file-offer" {
            guard file == nil, let size = message["size"] as? Int, (1...Self.limit).contains(size),
                  let name = message["name"] as? String, name.utf16.count <= 200,
                  let hash = message["hash"] as? String, hash.utf8.count == 43 else {
                try enqueue("file-cancel", ["id": id]); return
            }
            file = FileItem(id: id, name: Self.safeName(name), digest: hash, length: size, step: .offered)
            return
        }
        guard let current = file, current.id == id else { return }
        switch type {
        case "file-cancel":
            buffer = Data(); file = nil; note = "Другое устройство отменило передачу."
        case "file-accept" where current.step == .sentOffer:
            file?.step = .sending
        case "file-done" where current.step == .awaitingHash:
            guard message["hash"] as? String == current.digest else { throw XAIPSError.invalid }
            buffer = Data()
            file?.step = .done
        case "file-part" where current.step == .receiving:
            guard message["offset"] as? Int == current.offset, let data = message["data"] as? String else {
                throw XAIPSError.invalid
            }
            let part = try XAIPSBytes.decode(data)
            guard part.count == min(Self.chunk, current.length - current.offset) else { throw XAIPSError.invalid }
            buffer.append(part)
            file?.offset += part.count
            if let received = file, received.offset == received.length {
                guard XAIPSBytes.digest(buffer) == current.digest else { throw XAIPSError.invalid }
                file?.step = .received
                try enqueue("file-done", ["id": id, "hash": current.digest])
            }
        default: throw XAIPSError.invalid
        }
    }

    nonisolated static func safeName(_ input: String) -> String {
        let safe = input.replacingOccurrences(of: #"[\p{C}\\/:*?"<>|]"#, with: "_", options: .regularExpression)
            .trimmingCharacters(in: CharacterSet(charactersIn: ". "))
        var result = String(safe.suffix(140))
        while result.utf16.count > 140 || result.utf8.count > 245 { result.removeFirst() }
        return result.isEmpty ? "Файл" : result
    }

    func offer(_ url: URL) async {
        guard stage == .connected, file == nil else { return }
        let checkpoint = epoch, maximum = Self.limit
        do {
            let (bytes, hash) = try await Task.detached(priority: .userInitiated) { () throws -> (Data, String) in
                let granted = url.startAccessingSecurityScopedResource()
                defer { if granted { url.stopAccessingSecurityScopedResource() } }
                let resource = try url.resourceValues(forKeys: [.fileSizeKey, .isRegularFileKey])
                guard resource.isRegularFile == true, let count = resource.fileSize, (1...maximum).contains(count) else {
                    throw XAIPSError.size
                }
                let handle = try FileHandle(forReadingFrom: url)
                defer { try? handle.close() }
                guard let bytes = try handle.read(upToCount: maximum + 1), bytes.count == count else { throw XAIPSError.size }
                return (bytes, XAIPSBytes.digest(bytes))
            }.value
            guard checkpoint == epoch, file == nil else { return }
            let identifier = withUnsafeBytes(of: UUID().uuid) { XAIPSBytes.encode(Data($0)) }
            let name = Self.safeName(url.lastPathComponent)
            try enqueue("file-offer", ["id": identifier, "name": name, "hash": hash, "size": bytes.count])
            buffer = bytes
            file = FileItem(id: identifier, name: name, digest: hash, length: bytes.count, step: .sentOffer)
        } catch { if checkpoint == epoch { note = error.localizedDescription } }
    }

    func acceptFile() {
        guard let current = file, current.step == .offered else { return }
        do {
            try enqueue("file-accept", ["id": current.id])
            buffer = Data()
            buffer.reserveCapacity(current.length)
            file?.step = .receiving
        } catch { close(error.localizedDescription) }
    }
    func cancelFile() {
        guard let current = file else { return }
        buffer = Data()
        file = nil
        guard current.step != .done && current.step != .received else { return }
        do { try enqueue("file-cancel", ["id": current.id]) } catch { close(error.localizedDescription) }
    }

    private func appendChunk() throws {
        guard let item = file, item.step == .sending, item.offset < item.length else { return }
        let end = min(item.length, item.offset + Self.chunk)
        try enqueue("file-part", ["id": item.id, "offset": item.offset,
                                  "data": XAIPSBytes.encode(buffer.subdata(in: item.offset..<end))])
        file?.offset = end
        if end == item.length { file?.step = .awaitingHash }
    }

    private func leave(_ info: [String: Any]) async throws {
        _ = try await api.request("/api/mini/link/leave", method: "POST", body: info)
    }
    func close(_ reason: String? = nil) {
        let info = auth
        epoch = UUID()
        job?.cancel(); job = nil
        auth = [:]; cipher = nil; remoteKey = ""; room = ""; code = ""
        receiverVerified = false; accepted = false; confirmed = false; ack = 0
        queue = []; messages = []; file = nil; buffer = Data()
        selectingFile = false; savingFile = false; stage = .start; note = reason
        if !info.isEmpty { Task { try? await leave(info) } }
    }
}
