import SwiftUI
import UniformTypeIdentifiers

private struct ExchangeDocument: FileDocument {
    static var readableContentTypes: [UTType] { [.data] }
    let data: Data
    init(_ data: Data) { self.data = data }
    init(configuration: ReadConfiguration) throws {
        guard let bytes = configuration.file.regularFileContents else { throw XAIPSError.invalid }
        data = bytes
    }
    func fileWrapper(configuration: WriteConfiguration) throws -> FileWrapper {
        FileWrapper(regularFileWithContents: data)
    }
}

@MainActor struct NativeExchangeView: View {
    @ObservedObject var store: NativeStore
    @StateObject private var exchange: NativeExchange
    @State private var entered = ""
    @State private var draft = ""
    @State private var confirmEnd = false
    @State private var confirmRemember = false
    @State private var confirmForget = false
    @State private var arrival: UUID?
    @Environment(\.scenePhase) private var phase
    init(store: NativeStore) {
        self.store = store
        _exchange = StateObject(wrappedValue: NativeExchange(api: store.api))
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                if let note = exchange.note {
                    Label(note, systemImage: "info.circle").font(.callout).foregroundStyle(.orange)
                }
                switch exchange.stage {
                case .start: start
                case .loading: ProgressView("Подключаемся…")
                case .waiting, .comparing: verification
                case .connected: live
                }
                Label("Только ваши устройства. При выходе чат и несохранённые файлы исчезнут. Обычные чаты Telegram не меняются.",
                      systemImage: "lock.shield")
                    .font(.footnote).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }.padding(.horizontal, 20).padding(.bottom, 24).frame(maxWidth: 690)
        }
        .scrollDismissesKeyboard(.interactively)
        .navigationTitle("Обмен")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            if exchange.stage == .connected {
                ToolbarItem(placement: .topBarTrailing) {
                    ExchangeDisplayStop(display: exchange.display)
                }
            }
            if exchange.stage != .start {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Завершить", role: .destructive) { confirmEnd = true }
                }
            }
        }
        .confirmationDialog("Завершить обмен? Несохранённые данные исчезнут.", isPresented: $confirmEnd, titleVisibility: .visible) {
            Button("Завершить", role: .destructive) { exchange.close() }
        }
        .fileImporter(isPresented: $exchange.selectingFile, allowedContentTypes: [.data]) { result in
            switch result {
            case .success(let url): Task { await exchange.offer(url) }
            case .failure: exchange.note = "Не удалось открыть выбранный файл."
            }
        }
        .fileExporter(isPresented: $exchange.savingFile, document: exchange.download.map(ExchangeDocument.init),
                      contentType: .data, defaultFilename: exchange.file?.name ?? "Файл") { result in
            if case .success = result { exchange.cancelFile(); exchange.note = "Файл сохранён" }
            else { exchange.note = "Файл не сохранён. Повторите попытку." }
        }
        .onChange(of: store.authorized) { _, authorized in if !authorized { exchange.close() } }
        .onChange(of: store.exchangeIdentity, initial: true) { _, identity in
            exchange.setIdentity(identity)
        }
        .onChange(of: phase) { _, value in
            if value != .active { exchange.display.inactive(background: value == .background) }
        }
        .onAppear {
            exchange.display.foreground = { [weak store, weak exchange] in
                store?.canSendActions() == true && exchange?.selectingFile == false && exchange?.savingFile == false
            }
            exchange.incoming = { arrival = UUID() }
        }
        .sensoryFeedback(.success, trigger: arrival)
        .overlay(alignment: .top) {
            if arrival != nil && phase == .active {
                Label("Новое сообщение", systemImage: "message.fill")
                    .font(.subheadline.weight(.semibold))
                    .padding(.horizontal, 18).padding(.vertical, 11)
                    .background(.regularMaterial, in: Capsule())
                    .shadow(color: .black.opacity(0.13), radius: 8, y: 3)
                    .allowsHitTesting(false)
                    .transition(.move(edge: .top).combined(with: .opacity))
            }
        }
        .task(id: arrival) {
            guard arrival != nil else { return }
            do { try await Task.sleep(for: .seconds(2)) } catch { return }
            arrival = nil
        }
        .confirmationDialog("Запомнить это устройство?", isPresented: $confirmRemember, titleVisibility: .visible) {
            Button("Запомнить") { exchange.remember() }
            Button("Отмена", role: .cancel) {}
        } message: {
            Text("Прежняя пара будет заменена. Подтвердите сохранение на обоих устройствах. Показ экрана всегда требует отдельного согласия.")
        }
        .confirmationDialog("Забыть устройство?", isPresented: $confirmForget, titleVisibility: .visible) {
            Button("Забыть", role: .destructive) { exchange.forget() }
            Button("Отмена", role: .cancel) {}
        }
        .onChange(of: exchange.stage) { _, next in
            if next == .start { draft = ""; entered = ""; arrival = nil; confirmRemember = false }
        }
        .privacySensitive()
        .overlay {
            if phase != .active {
                ZStack { Color.black; Image(systemName: "lock.shield").font(.largeTitle) }.ignoresSafeArea()
            }
        }
        .onDisappear { exchange.incoming = nil; exchange.close() }
    }

    @ViewBuilder private var start: some View {
        if exchange.hasPair {
            VStack(alignment: .leading, spacing: 12) {
                Label("Знакомое устройство", systemImage: "checkmark.shield").font(.headline)
                Text("Нажмите «Подключиться без кода» на обоих устройствах.")
                    .font(.callout).foregroundStyle(.secondary)
                Button("Подключиться без кода") { exchange.reconnect() }
                    .buttonStyle(.borderedProminent).controlSize(.large)
                    .accessibilityIdentifier("exchangeReconnect")
                Button("Забыть устройство", role: .destructive) { confirmForget = true }
            }.frame(maxWidth: .infinity, alignment: .leading).padding(20)
                .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 24))
        }
        VStack(alignment: .leading, spacing: 14) {
            Image(systemName: "laptopcomputer.and.iphone").font(.system(size: 42, weight: .medium))
            Text("Первое устройство").font(.title2.bold())
            Text("На втором устройстве откройте «Обмен» в том же аккаунте XASS.").foregroundStyle(.white.opacity(0.84))
            Button("Создать код") { exchange.connect() }
                .buttonStyle(.borderedProminent).tint(.white).foregroundStyle(.indigo).controlSize(.large)
                .accessibilityIdentifier("exchangeCreate")
        }
        .foregroundStyle(.white).frame(maxWidth: .infinity, alignment: .leading).padding(24)
        .background(LinearGradient(colors: [Color(red: 0.1, green: 0.21, blue: 0.43), .indigo], startPoint: .topLeading, endPoint: .bottomTrailing),
                    in: RoundedRectangle(cornerRadius: 26, style: .continuous))
        VStack(alignment: .leading, spacing: 14) {
            Text("У меня есть код").font(.title2.bold())
            TextField("XXXXX XXXXX", text: $entered).textInputAutocapitalization(.characters)
                .autocorrectionDisabled().font(.title3.monospaced()).textFieldStyle(.roundedBorder)
                .accessibilityLabel("Код подключения").accessibilityIdentifier("exchangeCode")
            Button("Подключиться") { exchange.connect(input: entered) }
                .buttonStyle(.bordered).controlSize(.large).disabled(entered.isEmpty)
        }.frame(maxWidth: .infinity, alignment: .leading).padding(22)
            .background(.thinMaterial, in: RoundedRectangle(cornerRadius: 24))
    }

    private var verification: some View {
        let waiting = exchange.stage == .waiting
        let number = waiting ? String(exchange.room.prefix(5)) + " " + String(exchange.room.suffix(5)) : exchange.code
        return VStack(spacing: 18) {
            Image(systemName: "lock.shield").font(.largeTitle).foregroundStyle(.tint)
            if exchange.reconnecting {
                Text("Знакомое устройство").font(.title2.bold())
                Text("На втором устройстве откройте «Обмен» и подключитесь без кода.")
                ProgressView(waiting ? "Ждём второе устройство…" : "Проверяем пару…")
            } else {
                Text(waiting ? "Код подключения" : "Сверьте цифры").font(.title2.bold())
                Text(number).font(.system(.largeTitle, design: .monospaced).bold())
                    .lineLimit(1).minimumScaleFactor(0.65)
                if waiting {
                    Text("Введите код на другом устройстве в течение двух минут.")
                    ProgressView()
                } else if exchange.accepted {
                    ProgressView("Ждём подтверждения на втором устройстве…")
                } else {
                    Text("Продолжайте только при совпадении цифр на обоих экранах.")
                    Button("Цифры совпадают") { exchange.verify() }.buttonStyle(.borderedProminent).controlSize(.large)
                    Button("Не совпадают", role: .destructive) { exchange.close(XAIPSError.mismatch.localizedDescription) }
                }
            }
        }.multilineTextAlignment(.center).frame(maxWidth: .infinity).padding(24)
            .background(.thinMaterial, in: RoundedRectangle(cornerRadius: 24))
    }

    @ViewBuilder private var live: some View {
        HStack {
            Label("XAIPS · На связи", systemImage: "lock.fill").foregroundStyle(.green).font(.headline)
            Spacer()
            Button { exchange.openFiles() } label: { Label("Файл", systemImage: "paperclip") }
                .buttonStyle(.bordered).disabled(exchange.file != nil)
        }
        if exchange.identity != nil && !exchange.reconnecting && !exchange.rememberedHere {
            Button { confirmRemember = true } label: { Label("Запомнить устройство", systemImage: "link") }
                .buttonStyle(.bordered).accessibilityIdentifier("exchangeRemember")
        }
        ExchangeDisplayCard(display: exchange.display)
        if let file = exchange.file { fileCard(file) }
        ForEach(exchange.messages) { item in
            Text(item.text).textSelection(.enabled).padding(.vertical, 10).padding(.horizontal, 15)
                .foregroundStyle(item.outgoing ? Color.white : Color.primary)
                .background(item.outgoing ? Color.blue : Color.secondary.opacity(0.18), in: RoundedRectangle(cornerRadius: 19))
                .frame(maxWidth: .infinity, alignment: item.outgoing ? .trailing : .leading)
        }
        HStack(alignment: .bottom) {
            TextField("Сообщение", text: $draft, axis: .vertical).lineLimit(1...5)
                .padding(12).background(.thinMaterial, in: RoundedRectangle(cornerRadius: 22))
            Button {
                if exchange.sendText(draft) { draft = "" }
            } label: { Image(systemName: "arrow.up.circle.fill").font(.largeTitle).frame(width: 44, height: 44) }
                .disabled(draft.isEmpty).accessibilityLabel("Отправить")
        }
    }

    private func fileCard(_ file: NativeExchange.FileItem) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Label(file.name, systemImage: "doc").lineLimit(3).font(.headline)
            Text(file.description + " · " + ByteCountFormatter.string(fromByteCount: Int64(file.length), countStyle: .file))
                .foregroundStyle(.secondary).font(.callout)
            if file.step == .receiving || file.step == .sending {
                ProgressView(value: Double(file.offset), total: Double(file.length))
            }
            HStack {
                if file.step == .offered {
                    Button("Принять") { exchange.acceptFile() }.buttonStyle(.borderedProminent)
                }
                if file.step == .received {
                    Button("Сохранить") { exchange.openFiles(saving: true) }.buttonStyle(.borderedProminent)
                }
                Button(file.step == .done || file.step == .received ? "Закрыть" : "Отменить") { exchange.cancelFile() }
            }
        }.frame(maxWidth: .infinity, alignment: .leading).padding(18)
            .background(.thinMaterial, in: RoundedRectangle(cornerRadius: 22))
    }
}
