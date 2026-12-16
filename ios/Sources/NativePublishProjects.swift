import SwiftUI

struct NativeProjectRevision {
    let projects: [NativeSiteProject]
    let revision: String
    let current: Bool

    init(_ json: [String: Any]) throws {
        guard json["ok"] as? Bool == true,
              let rows = json["projects"] as? [[String: Any]],
              let value = json["revision"] as? String,
              value.range(of: #"\A[0-9a-f]{64}\z"#, options: .regularExpression) != nil,
              let current = json["current"] as? Bool else { throw OwnerAPIError.invalidResponse }
        let items = rows.map(NativeSiteProject.init)
        guard Set(items.map(\.id)).count == items.count,
              items.allSatisfy({ !$0.id.isEmpty && !$0.title.isEmpty }) else { throw OwnerAPIError.invalidResponse }
        self.projects = items
        self.revision = value
        self.current = current
    }
}

@MainActor struct NativePublishProjects: View {
    @ObservedObject var store: NativeStore
    @ObservedObject var workspace: NativeWorkspaceStore
    @State private var draft: NativeProjectRevision?
    @State private var note = ""
    @State private var busy = false
    @State private var confirm = false
    @State private var operation: Task<Void, Never>?

    var body: some View {
        List {
            if busy { ProgressView("Проверяю…") }
            if !note.isEmpty { Text(note).foregroundStyle(.secondary) }
            if let draft, store.authorized {
                Section {
                    ForEach(draft.projects) { project in
                        VStack(alignment: .leading, spacing: 5) {
                            Text(project.title).font(.headline)
                            if !project.subtitle.isEmpty { Text(project.subtitle) }
                            if !project.description.isEmpty { Text(project.description).font(.callout) }
                            if !project.url.isEmpty {
                                Text(verbatim: project.url).foregroundStyle(.secondary).textSelection(.enabled)
                            }
                            if !project.coverSource.isEmpty {
                                Label("С обложкой", systemImage: "photo").font(.caption).foregroundStyle(.secondary)
                            }
                        }.padding(.vertical, 4)
                    }
                    if draft.projects.isEmpty { Text("На публичной странице не останется проектов.") }
                } header: { Text("На сайте · \(draft.projects.count)") }
                if draft.current {
                    Label("Эта версия уже на сайте", systemImage: "checkmark.circle.fill").foregroundStyle(.green)
                } else {
                    Button("Опубликовать на сайте") { confirm = true }.disabled(busy)
                }
            }
            Button("Обновить предпросмотр") { operation = Task { await refresh() } }
                .disabled(busy || !store.authorized)
        }
        .navigationTitle("Предпросмотр")
        .navigationBarTitleDisplayMode(.inline)
        .task { await refresh() }
        .onDisappear { operation?.cancel() }
        .onChange(of: store.authorized) { _, value in
            if !value { operation?.cancel(); draft = nil; note = ""; confirm = false }
        }
        .confirmationDialog("Заменить публичный список проектов?", isPresented: $confirm, titleVisibility: .visible) {
            Button("Опубликовать") {
                if let reviewed = draft { operation = Task { await publish(reviewed) } }
            }
            Button("Отмена", role: .cancel) {}
        } message: { Text("Заголовки, ссылки, описания и обложки будут видны всем посетителям сайта.") }
    }

    private func refresh() async {
        guard !busy && store.authorized else { return }
        busy = true; note = ""; draft = nil
        defer { busy = false }
        do {
            let response = try await workspace.api.request("/api/mini/site/projects/preview", method: "GET", body: nil)
            try Task.checkCancellation()
            guard store.authorized else { return }
            draft = try NativeProjectRevision(response)
        } catch { if !Task.isCancelled { note = error.localizedDescription } }
    }

    private func publish(_ reviewed: NativeProjectRevision) async {
        guard !busy && store.authorized && !reviewed.current && draft?.revision == reviewed.revision else { return }
        busy = true; note = ""
        defer { busy = false }
        do {
            let proof = try await store.authorization.proof(purpose: "projects:publish",
                binding: ["revision": reviewed.revision], reason: "Опубликовать проверенные проекты на сайте")
            try Task.checkCancellation()
            guard store.authorized else { return }
            let response = try await workspace.api.request("/api/mini/site/projects/publish", method: "POST",
                body: ["revision": reviewed.revision, "action_proof": proof])
            try Task.checkCancellation()
            guard store.authorized else { return }
            guard response["ok"] as? Bool == true, response["revision"] as? String == reviewed.revision else {
                throw OwnerAPIError.invalidResponse
            }
            note = "Опубликовано проектов: \(reviewed.projects.count)."
            draft = nil
            await workspace.load("site")
        } catch {
            if !Task.isCancelled { note = error.localizedDescription; draft = nil }
        }
    }
}
