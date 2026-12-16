import SwiftUI
import CryptoKit

@MainActor struct NativeModelsChat: View {
    struct Message: Identifiable {
        let id = UUID()
        let role: String
        let content: String
        var binding: [String: String] {
            let hash = SHA256.hash(data: Data(content.utf8)).map { String(format: "%02x", $0) }.joined()
            return ["role": role, "sha256": hash]
        }
        var object: [String: String] { ["role": role, "content": content] }
    }

    @ObservedObject var store: NativeStore
    @State private var models: [String: [String]] = [:]
    @State private var notes: [String: String] = [:]
    @State private var current = "ollama"
    @State private var model = ""
    @State private var draft = ""
    @State private var busy = false
    @State private var notice = ""
    @State private var job: Task<Void, Never>?
    @State private var histories: [String: [Message]] = [:]
    private var scope: String { current + ":" + model }
    private var messages: [Message] { histories[scope] ?? [] }

    var body: some View {
        VStack(spacing: 12) {
            Picker("Провайдер", selection: $current) {
                Text("Ollama").tag("ollama")
                Text("Hermes").tag("hermes")
            }.pickerStyle(.segmented).disabled(busy).padding(.horizontal)
            if !model.isEmpty {
                HStack {
                    Picker("Модель", selection: $model) {
                        ForEach(models[current] ?? [], id: \.self) { name in Text(name).tag(name) }
                    }
                    Spacer()
                    Button("Новый диалог") { histories[scope] = []; draft = ""; notice = "" }
                }.disabled(busy).padding(.horizontal)
            }
            if !notice.isEmpty {
                Text(notice).font(.callout).foregroundStyle(.orange).padding(.horizontal)
            }
            if model.isEmpty && !busy {
                ContentUnavailableView(current == "ollama" ? "Ollama" : "Hermes",
                    systemImage: current == "ollama" ? "cpu" : "sparkles",
                    description: Text(notes[current] ?? "Проверьте доступ к серверу."))
            } else {
                conversation
            }
            if busy { ProgressView("Ждём ответ…") }
            if !model.isEmpty {
                HStack(alignment: .bottom) {
                    TextField("Сообщение", text: $draft, axis: .vertical)
                        .lineLimit(1...5).padding(12)
                        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 22))
                    Button { job = Task { await send() } } label: {
                        Image(systemName: "arrow.up.circle.fill").font(.largeTitle).frame(width: 44, height: 44)
                    }
                    .accessibilityLabel("Отправить")
                    .disabled(draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }.padding(.horizontal).disabled(busy)
            }
        }
        .navigationTitle("Модели ИИ").navigationBarTitleDisplayMode(.inline)
        .toolbar {
            Button { job = Task { await reload() } } label: { Label("Обновить модели", systemImage: "arrow.clockwise") }
                .disabled(busy)
        }
        .onChange(of: current) { _, value in model = models[value]?.first ?? ""; draft = ""; notice = "" }
        .onChange(of: model) { _, _ in draft = "" }
        .task { await reload() }
        .onDisappear { job?.cancel(); histories = [:]; draft = "" }
        .onChange(of: store.authorized) { _, authorized in if !authorized { job?.cancel(); histories = [:]; draft = "" } }
    }

    private var conversation: some View {
        ScrollViewReader { reader in
            ScrollView {
                LazyVStack(spacing: 10) {
                    Text(current == "ollama" ? "Запрос получит локальная Ollama на узле XASS." :
                        "Запрос получит Hermes. Настроенный в нём провайдер может быть внешним.")
                        .font(.footnote).foregroundStyle(.secondary)
                    Text("В контексте — до пяти предыдущих ответов этой модели.")
                        .font(.footnote).foregroundStyle(.secondary)
                    ForEach(messages) { turn in
                        let mine = turn.role == "user"
                        Text(turn.content).textSelection(.enabled).padding(13)
                            .foregroundStyle(mine ? Color.white : Color.primary)
                            .background(mine ? Color.blue : Color.secondary.opacity(0.17), in: RoundedRectangle(cornerRadius: 19))
                            .frame(maxWidth: .infinity, alignment: mine ? .trailing : .leading).id(turn.id)
                    }
                }.padding(.horizontal)
            }
            .scrollDismissesKeyboard(.interactively)
            .onChange(of: messages.last?.id) { _, id in if let id { reader.scrollTo(id, anchor: .bottom) } }
        }
    }

    private func reload() async {
        guard !busy && store.authorized else { return }
        busy = true; notice = ""
        defer { busy = false }
        do {
            let result = try await store.api.request("/api/mini/models", method: "GET", body: nil)
            guard let providers = result["providers"] as? [[String: Any]] else { throw OwnerAPIError.invalidResponse }
            models = [:]; notes = [:]
            for entry in providers {
                guard let id = entry["id"] as? String, ["ollama", "hermes"].contains(id) else { continue }
                models[id] = entry["models"] as? [String] ?? []
                notes[id] = entry["note"] as? String
            }
            if !(models[current] ?? []).contains(model) { model = models[current]?.first ?? "" }
        } catch {
            model = ""; models = [:]
            notice = error.localizedDescription
        }
    }

    private func send() async {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard store.authorized && !busy && !model.isEmpty && !text.isEmpty else { return }
        guard text.utf16.count <= 4000 else { notice = "До 4000 символов в одном сообщении."; return }
        busy = true; notice = ""
        defer { busy = false }
        let prompt = Message(role: "user", content: text)
        let previous = messages
        var context = Array(previous.suffix(10)) + [prompt]
        while context.reduce(0, { $0 + $1.content.utf16.count }) > 24000 { context.removeFirst(2) }
        do {
            let proof = try await store.authorization.proof(purpose: "xass-ai:dialogue",
                binding: ["provider": current, "model": model, "messages": context.map(\.binding)],
                reason: "Отправить сообщение в " + (current == "hermes" ? "Hermes" : "Ollama"))
            try Task.checkCancellation()
            histories[scope] = previous + [prompt]
            draft = ""
            let result = try await store.api.request("/api/mini/models/chat", method: "POST",
                body: ["provider": current, "model": model, "messages": context.map(\.object), "action_proof": proof])
            try Task.checkCancellation()
            guard result["provider"] as? String == current, result["model"] as? String == model,
                  let reply = result["content"] as? String else { throw OwnerAPIError.invalidResponse }
            histories[scope] = Array((previous + [prompt, Message(role: "assistant", content: reply)]).suffix(60))
        } catch {
            guard !Task.isCancelled else { return }
            histories[scope] = previous
            draft = text
            notice = error.localizedDescription
        }
    }
}
