import AppKit
import SwiftUI

@main
@MainActor
struct XASSMacStatusApp: App {
    @NSApplicationDelegateAdaptor(WindowLifecycle.self) private var lifecycle
    @StateObject private var agent = StatusAgent()

    var body: some Scene {
        Window("XASS · Статус Mac", id: "status") {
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
    @State private var address = ""
    @State private var label = ""
    @State private var code = ""
    @State private var consent = false

    var body: some View {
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
        .padding(24)
        .frame(minWidth: 470, minHeight: 320)
        .onDisappear { clear() }
    }

    private func clear() {
        agent.disconnect()
        address = ""
        label = ""
        code = ""
        consent = false
    }
}