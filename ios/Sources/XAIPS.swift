import CryptoKit
import Foundation

/// XAIPS/1 wire format shared with miniapp-xaips.js. All state belongs to one pair.
enum XAIPSError: LocalizedError {
    case invalid, inactive, mismatch, size
    var errorDescription: String? {
        switch self {
        case .invalid: return "Пакет не прошёл проверку XAIPS. Создайте новое подключение."
        case .inactive: return "Сеанс завершён. Создайте новый код."
        case .mismatch: return "Цифры не совпали. Связь прервана."
        case .size: return "Выберите один непустой файл размером до 32 МБ."
        }
    }
}

enum XAIPSBytes {
    static func encode(_ bytes: Data) -> String {
        bytes.base64EncodedString().replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
    }
    static func decode(_ text: String) throws -> Data {
        var source = text.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        source += String(repeating: "=", count: (4 - source.utf8.count % 4) % 4)
        guard !text.isEmpty, let data = Data(base64Encoded: source), encode(data) == text else { throw XAIPSError.invalid }
        return data
    }
    static func digest(_ bytes: Data) -> String { encode(Data(SHA256.hash(data: bytes))) }
}

final class XAIPSIdentity {
    private var secret: P256.KeyAgreement.PrivateKey?
    let key: String
    init(_ generated: P256.KeyAgreement.PrivateKey = .init()) {
        secret = generated
        key = XAIPSBytes.encode(generated.publicKey.x963Representation)
    }
    func pair(room: String, other: String, creator: Bool) throws -> XAIPSCipher {
        guard let secret, room.range(of: #"^[2-9A-HJ-NP-Z]{10}$"#, options: .regularExpression) != nil,
              other != key, other.utf8.count == 87 else { throw XAIPSError.invalid }
        self.secret = nil
        let publicKey = try P256.KeyAgreement.PublicKey(x963Representation: XAIPSBytes.decode(other))
        let shared = try secret.sharedSecretFromKeyAgreement(with: publicKey)
        let keys = creator ? [key, other] : [other, key]
        return XAIPSCipher(shared: shared, room: room, keys: keys, creator: creator)
    }
}

final class XAIPSCipher {
    let verification: String
    private let outward: SymmetricKey
    private let inward: SymmetricKey
    private let pairing: SymmetricKey
    private let transcript: String
    private let outbound: String
    private let inbound: String
    private(set) var received = 0
    private var sent = 0

    fileprivate init(shared: SharedSecret, room: String, keys: [String], creator: Bool) {
        let prefix = "XASS/XAIPS/1"
        let context = ([prefix, room] + keys).joined(separator: "|")
        let salt = Data(SHA256.hash(data: Data(context.utf8)))
        func expand(_ purpose: String, bytes: Int = 32) -> SymmetricKey {
            shared.hkdfDerivedSymmetricKey(using: SHA256.self, salt: salt,
                sharedInfo: Data((prefix + "/" + purpose).utf8), outputByteCount: bytes)
        }
        transcript = context
        outbound = creator ? "A>B" : "B>A"
        inbound = creator ? "B>A" : "A>B"
        outward = expand("data/" + outbound)
        inward = expand("data/" + inbound)
        pairing = expand("local-pair-v1")
        let number = expand("compare", bytes: 4).withUnsafeBytes { bytes in
            bytes.reduce(UInt32.zero) { ($0 << 8) | UInt32($1) }
        }
        let digits = String(format: "%08u", number % 100_000_000)
        verification = String(digits.prefix(4)) + " " + String(digits.suffix(4))
    }

    // Persist only the domain-separated pairing secret, never a transport
    // key. Authenticate both directions of the fresh transcript on reconnect.
    func localPair() -> Data { pairing.withUnsafeBytes { Data($0) } }

    static func rendezvous(_ key: Data) throws -> String {
        guard key.count == 32 else { throw XAIPSError.invalid }
        let tag = HMAC<SHA256>.authenticationCode(for: Data("XASS/XAIPS/1/meeting-v1".utf8),
                                                  using: SymmetricKey(data: key))
        return XAIPSBytes.encode(Data(tag))
    }
    private func binding(_ direction: String) -> Data {
        Data("\(transcript)|resume-v1|\(direction)".utf8)
    }
    func proof(_ key: Data) throws -> String {
        guard key.count == 32 else { throw XAIPSError.invalid }
        let tag = HMAC<SHA256>.authenticationCode(for: binding(outbound), using: SymmetricKey(data: key))
        return XAIPSBytes.encode(Data(tag))
    }
    func accepts(_ proof: String, key: Data) -> Bool {
        guard key.count == 32, proof.utf8.count == 43,
              let tag = try? XAIPSBytes.decode(proof) else { return false }
        return HMAC<SHA256>.isValidAuthenticationCode(tag, authenticating: binding(inbound),
                                                       using: SymmetricKey(data: key))
    }

    private func nonce(_ sequence: Int) throws -> AES.GCM.Nonce {
        var bytes = Data(repeating: 0, count: 8)
        withUnsafeBytes(of: UInt32(sequence).bigEndian) { bytes.append(contentsOf: $0) }
        return try AES.GCM.Nonce(data: bytes)
    }
    private func aad(_ direction: String, _ sequence: Int) -> Data {
        Data("\(transcript)|\(direction)|\(sequence)".utf8)
    }

    func seal(_ message: [String: Any]) throws -> [String: Any] {
        let body = try JSONSerialization.data(withJSONObject: message, options: .withoutEscapingSlashes)
        guard sent < Int(UInt32.max), body.count <= 71_424 else { throw XAIPSError.invalid }
        sent += 1
        let packet = try AES.GCM.seal(body, using: outward, nonce: nonce(sent), authenticating: aad(outbound, sent))
        return ["seq": sent, "box": XAIPSBytes.encode(packet.ciphertext + packet.tag)]
    }
    func open(_ packet: [String: Any]) throws -> [String: Any] {
        guard let seq = packet["seq"] as? Int, seq == received + 1, seq <= Int(UInt32.max),
              let box = packet["box"] as? String, box.utf8.count <= 98_304 else { throw XAIPSError.invalid }
        let bytes = try XAIPSBytes.decode(box)
        guard bytes.count > 16 else { throw XAIPSError.invalid }
        let sealed = try AES.GCM.SealedBox(nonce: nonce(seq), ciphertext: bytes.dropLast(16), tag: bytes.suffix(16))
        let data = try AES.GCM.open(sealed, using: inward, authenticating: aad(inbound, seq))
        guard let message = try JSONSerialization.jsonObject(with: data) as? [String: Any] else { throw XAIPSError.invalid }
        received += 1
        return message
    }
}
