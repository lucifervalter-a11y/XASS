import SwiftUI

private struct ExchangeSurface: UIViewRepresentable {
    let source: UIView
    func makeUIView(context: Context) -> UIView { source }
    func updateUIView(_ uiView: UIView, context: Context) {}
}

@MainActor struct ExchangeDisplayStop: View {
    @ObservedObject var display: ExchangeDisplay
    var body: some View {
        if [.negotiating, .permission, .prepared, .presenting, .viewing].contains(display.phase) {
            Button(role: .destructive) { display.stop() } label: {
                Label("Остановить показ", systemImage: "stop.circle.fill")
                    .symbolRenderingMode(.monochrome).foregroundStyle(.red)
            }.accessibilityIdentifier("exchangeStopInToolbar")
        }
    }
}

@MainActor struct ExchangeDisplayCard: View {
    @ObservedObject var display: ExchangeDisplay
    @State private var confirmPresentation = false
    @State private var zoom: CGFloat = 1

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Label("Экран", systemImage: "rectangle.on.rectangle").font(.headline)
                Spacer()
                if display.phase != .idle {
                    Button(role: .destructive) { display.stop() } label: {
                        Text(display.phase == .invited || display.phase == .requested ? "Отклонить" : "Остановить")
                    }.accessibilityIdentifier("exchangeStopVideo")
                }
            }
            if let text = display.notice { Text(text).font(.callout).foregroundStyle(.secondary) }
            switch display.phase {
            case .idle:
                if display.supported {
                    Text("Одна локальная сеть · только видео, без управления")
                        .font(.footnote).foregroundStyle(.secondary)
                    ViewThatFits(in: .horizontal) {
                        HStack(spacing: 10) { actions }
                        VStack(alignment: .leading, spacing: 12) { actions }
                    }
                } else {
                    Text("На втором устройстве нет поддержки видео. Сообщения и файлы доступны.")
                        .font(.callout).foregroundStyle(.secondary)
                }
            case .requested:
                Text("Второе устройство просит показать XASS. Сейчас ничего не передаётся.")
                offer
            case .requesting:
                ProgressView("Ждём выбора окна на другом устройстве…")
            case .invited:
                Text("Вам предлагают посмотреть экран. Ваш экран останется скрыт.")
                Button("Смотреть") { display.watch() }.buttonStyle(.borderedProminent).controlSize(.large)
                    .accessibilityIdentifier("exchangeWatch")
            case .waiting:
                ProgressView("Ждём согласия на просмотр…")
            case .watchingOffer, .negotiating:
                ProgressView("Соединяем устройства…")
            case .permission:
                Text("Разрешите показ приложения в системном окне iOS. Звук не передаётся.")
            case .prepared:
                Text("Собеседник готов. После запуска ему будет виден экран XASS, включая текст этого чата.")
                Button("Начать показ XASS",role: .destructive) { display.beginFrames() }
                    .buttonStyle(.borderedProminent).controlSize(.large)
                    .accessibilityIdentifier("exchangeBeginDisplay")
            case .presenting:
                Label("Вы показываете XASS", systemImage: "record.circle.fill").foregroundStyle(.red)
                Text("Другому устройству видны сообщения в этом окне. При выходе показ остановится.")
                    .font(.footnote).foregroundStyle(.secondary)
            case .viewing:
                if let source = display.surface {
                    GeometryReader { area in
                        ScrollView([.vertical, .horizontal]) {
                            ExchangeSurface(source: source)
                                .frame(width: area.size.width * zoom, height: area.size.height * zoom)
                        }
                        .scrollDisabled(zoom == 1)
                    }
                    .frame(height: 285)
                    .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                    .accessibilityLabel("Экран другого устройства")
                    Button(zoom == 1 ? "Увеличить вдвое" : "По размеру окна") { zoom = zoom == 1 ? 2 : 1 }
                        .font(.callout)
                }
            }
        }
        .onChange(of: display.phase) { _, step in
            if step == .idle { confirmPresentation = false; zoom = 1 }
        }
        .padding(18)
        .background(.thinMaterial, in: RoundedRectangle(cornerRadius: 24, style: .continuous))
        .confirmationDialog("Показать экран XASS?", isPresented: $confirmPresentation, titleVisibility: .visible) {
            Button("Пригласить к просмотру") { display.offer() }
            Button("Отмена", role: .cancel) {}
        } message: {
            Text("После отдельного подтверждения будет виден экран приложения и содержимое чата. Камера и микрофон не нужны.")
        }
    }

    private var offer: some View {
        Button("Показать XASS") { confirmPresentation = true }.buttonStyle(.bordered)
            .accessibilityIdentifier("exchangePresent")
    }
    @ViewBuilder private var actions: some View {
        Button("Запросить показ") { display.request() }.buttonStyle(.borderedProminent)
            .accessibilityIdentifier("exchangeRequestDisplay")
        offer
    }
}
