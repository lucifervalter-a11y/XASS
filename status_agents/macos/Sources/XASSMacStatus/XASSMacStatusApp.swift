import AppKit
import SwiftUI

@main
@MainActor
struct XASSMacStatusApp: App {
    @NSApplicationDelegateAdaptor(WindowLifecycle.self) private var lifecycle
    @StateObject private var agent = StatusAgent()

    var body: some Scene {
        Window("XASS", id: "status") {
            StatusView(agent: agent)
        }
    }
}

@MainActor
private final class WindowLifecycle: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        NSApp.activate(ignoringOtherApps: true)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}

@MainActor
private struct StatusView: View {
    @ObservedObject var agent: StatusAgent
    @State private var address = "https://redvps.site"
    @State private var label = ""
    @State private var code = ""
    @State private var consent = false

    @State private var section: Page? = .overview
    @StateObject private var library = MacLibrary()
    @Environment(\.openURL) private var openURL
    private enum Page: String, CaseIterable, Identifiable {
        case overview = "Обзор", music = "Музыка", device = "Этот Mac"
        var id: String { rawValue }
        var icon: String {
            switch self {
            case .overview: return "house"
            case .music: return "music.note"
            case .device: return "desktopcomputer"
            }
        }
    }

    var body: some View {
        NavigationSplitView {
            List(selection: $section) {
                Section("XASS") {
                    ForEach(Page.allCases) { tab in
                        Label(tab.rawValue, systemImage: tab.icon).tag(tab)
                    }
                }
                Section("В браузере") {
                    web("Обмен", icon: "arrow.left.arrow.right", view: "link")
                    web("Модели ИИ", icon: "sparkles", view: "models")
                    web("Медиатека XASS", icon: "music.note.list", view: "music")
                }
            }
            .listStyle(.sidebar).navigationSplitViewColumnWidth(min: 186, ideal: 204)
        } detail: {
            VStack(spacing: 0) {
                switch section ?? .overview {
                case .overview: overview
                case .music: MacLibraryView(library: library)
                case .device: device
                }
                if library.current != nil {
                    Divider()
                    MacPlaybackBar(library: library).background(.bar)
                }
            }
            .navigationTitle((section ?? .overview).rawValue)
        }
        .frame(minWidth: 775, minHeight: 575)
        .onDisappear { library.clear(); clear() }
    }

    private func web(_ name: String, icon: String, view: String) -> some View {
        Button {
            guard let origin = httpsOrigin(address),
                  var url = URLComponents(url: origin, resolvingAgainstBaseURL: false) else { return }
            url.path = "/miniapp.php"
            url.queryItems = [URLQueryItem(name: "standalone", value: "1"), URLQueryItem(name: "view", value: view)]
            if let target = url.url { openURL(target) }
        } label: {
            HStack { Label(name, systemImage: icon); Spacer(); Image(systemName: "arrow.up.right").font(.caption) }
        }.buttonStyle(.plain).disabled(httpsOrigin(address) == nil)
    }

    private var overview: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                Text("Мой XASS").font(.largeTitle.bold())
                HStack(spacing: 14) {
                    tile("Обмен", icon: "laptopcomputer.and.iphone", hint: "В браузере XASS", color: .blue) {
                        web("Связать устройства", icon: "arrow.left.arrow.right", view: "link")
                    }
                    tile("Музыка", icon: "waveform", hint: "На этом Mac", color: .pink) {
                        Button("Открыть плеер") { section = .music }.buttonStyle(.plain)
                    }
                }
                VStack(alignment: .leading, spacing: 14) {
                    Label(agent.name ?? "Этот Mac", systemImage: "desktopcomputer").font(.title2.bold())
                    Text(agent.message).foregroundStyle(.secondary)
                    Button("Управление привязкой") { section = .device }
                }
                .frame(maxWidth: .infinity, alignment: .leading).padding(22)
                .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 20))
                Text("Браузер открывается отдельно, без передачи ключа статуса. Адрес XASS меняется в разделе «Этот Mac».")
                    .font(.callout).foregroundStyle(.secondary)
            }.padding(26)
        }
    }

    private func tile<Content: View>(_ name: String, icon: String, hint: String, color: Color,
                                     @ViewBuilder action: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Image(systemName: icon).font(.system(size: 28))
            Text(name).font(.title.bold())
            Text(hint).foregroundStyle(.white.opacity(0.82))
            action().padding(.horizontal, 12).padding(.vertical, 9).background(.white.opacity(0.14), in: Capsule())
        }
        .frame(maxWidth: .infinity, minHeight: 157, alignment: .leading).padding(21).foregroundStyle(.white)
        .background(LinearGradient(colors: [color.opacity(0.88), Color(red: 0.13, green: 0.12, blue: 0.23)],
                                  startPoint: .topTrailing, endPoint: .bottomLeading), in: RoundedRectangle(cornerRadius: 23))
    }

    private var device: some View {
        Form {
            if let name = agent.name {
                Text("Устройство: \(name)")
                Text("Сервер: \(address)")
                Toggle("Заряд батареи, если доступен", isOn: $agent.shareBattery)
                    .disabled(agent.busy)
                Toggle("Тепловое состояние системы", isOn: $agent.shareThermal)
                    .disabled(agent.busy)
                Button("Отправить статус") { agent.sendStatus() }.disabled(agent.busy)
            } else {
                Group {
                    TextField("HTTPS-адрес сервера владельца", text: $address)
                    TextField("Название этого устройства", text: $label)
                    SecureField("Одноразовый код владельца", text: $code)
                    Toggle("Разрешаю привязать этот Mac к указанному серверу", isOn: $consent)
                    Button("Привязать") {
                        if agent.pair(origin: address, label: label, code: code, consent: consent) != nil {
                            code = ""
                            consent = false
                        }
                    }.disabled(!consent || code.isEmpty || label.isEmpty || address.isEmpty)
                }.disabled(agent.busy)
            }
            Text(agent.message)
            Text("При привязке сервер получает код и выбранное имя. При отправке статуса — присвоенное имя, метку macOS и включённые показатели. Ключ действует в памяти до отключения или выхода. Привязку на сервере отзывает владелец.")
                .font(.callout)
            if agent.name != nil || agent.busy {
                Button("Отключить и забыть на этом Mac") { clear() }
            }
        }
        .formStyle(.grouped)
        .padding(12)
    }

    private func clear() {
        agent.disconnect()
        address = ""
        label = ""
        code = ""
        consent = false
    }
}
