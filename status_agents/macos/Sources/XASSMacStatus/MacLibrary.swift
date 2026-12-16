import SwiftUI
import AppKit
import AVFoundation
import UniformTypeIdentifiers

@MainActor final class MacLibrary: NSObject, ObservableObject, AVAudioPlayerDelegate {
    @Published private(set) var files: [URL] = []
    @Published private(set) var index: Int?
    @Published private(set) var playing = false
    @Published private(set) var progress = 0.0
    @Published private(set) var duration = 0.0
    @Published var note = ""
    @Published var volume = 0.8 { didSet { player?.volume = Float(volume) } }
    private var player: AVAudioPlayer?
    private var watcher: Task<Void, Never>?
    private var scopedFile: URL?
    var current: URL? { index.flatMap { files.indices.contains($0) ? files[$0] : nil } }

    func pick() {
        let dialog = NSOpenPanel()
        dialog.allowedContentTypes = [.audio]
        dialog.allowsMultipleSelection = true
        dialog.canChooseDirectories = false
        dialog.prompt = "Добавить в очередь"
        guard dialog.runModal() == .OK else { return }
        let urls = Array(dialog.urls.filter(\.isFileURL).prefix(250))
        guard !urls.isEmpty else { return }
        clear()
        files = urls
        play(0)
    }

    func play(_ position: Int) {
        guard files.indices.contains(position) else { return }
        releasePlayer()
        index = position
        let url = files[position]
        if url.startAccessingSecurityScopedResource() { scopedFile = url }
        do {
            let audio = try AVAudioPlayer(contentsOf: url)
            audio.delegate = self
            audio.volume = Float(volume)
            player = audio
            guard audio.prepareToPlay(), audio.duration.isFinite, audio.duration > 0 else {
                throw CocoaError(.fileReadCorruptFile)
            }
            duration = audio.duration
            toggle()
        } catch {
            releasePlayer()
            note = "Не удалось открыть этот файл. Проверьте формат и доступ."
        }
    }

    func toggle() {
        guard let player else { if let index { play(index) }; return }
        watcher?.cancel()
        if player.isPlaying {
            player.pause()
            playing = false
        } else {
            playing = player.play()
            note = playing ? "" : "Проверьте устройство вывода звука."
            guard playing else { return }
            watcher = Task { [weak self] in
                while !Task.isCancelled {
                    if let audio = self?.player { self?.progress = audio.currentTime } else { return }
                    try? await Task.sleep(nanoseconds: 300_000_000)
                }
            }
        }
    }

    func seek(_ newValue: Double) {
        guard newValue.isFinite else { return }
        progress = max(0, min(newValue, duration))
        player?.currentTime = progress
    }

    nonisolated func audioPlayerDidFinishPlaying(_ source: AVAudioPlayer, successfully flag: Bool) {
        let identity = ObjectIdentifier(source)
        Task { @MainActor [weak self] in
            guard let self, let active = self.player, ObjectIdentifier(active) == identity, let index = self.index else { return }
            if flag && self.files.indices.contains(index + 1) {
                self.play(index + 1)
            } else {
                self.playing = false
                self.watcher?.cancel()
                self.seek(0)
                self.note = flag ? "Очередь завершена" : "Проигрывание прервано"
            }
        }
    }

    private func releasePlayer() {
        watcher?.cancel()
        watcher = nil
        player?.delegate = nil
        player?.stop()
        player = nil
        scopedFile?.stopAccessingSecurityScopedResource()
        scopedFile = nil
        playing = false
        progress = 0
        duration = 0
    }
    func clear() {
        releasePlayer()
        files = []
        index = nil
        note = ""
    }
}

@MainActor struct MacLibraryView: View {
    @ObservedObject var library: MacLibrary
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Text("Моя очередь").font(.title.bold())
                Spacer()
                Button { library.pick() } label: { Label("Выбрать файлы", systemImage: "plus") }
                    .buttonStyle(.borderedProminent).tint(.pink)
            }
            if library.files.isEmpty {
                VStack(spacing: 12) {
                    Image(systemName: "music.note.list").font(.system(size: 44)).foregroundStyle(.pink)
                    Text("Музыка на этом Mac").font(.title2.bold())
                    Text("Выберите до 250 аудиофайлов. Они останутся на компьютере.")
                        .multilineTextAlignment(.center).foregroundStyle(.secondary)
                }.frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                List(Array(library.files.enumerated()), id: \.offset) { index, url in
                    Button { library.play(index) } label: {
                        HStack(spacing: 12) {
                            Image(systemName: index == library.index ? "waveform" : "music.note")
                                .foregroundStyle(index == library.index ? Color.pink : Color.secondary).frame(width: 30)
                            Text(url.deletingPathExtension().lastPathComponent).lineLimit(1)
                            Spacer()
                            Text(url.pathExtension.uppercased()).font(.caption).foregroundStyle(.secondary)
                        }.padding(.vertical, 8).contentShape(Rectangle())
                    }.buttonStyle(.plain)
                }
                Button("Очистить очередь") { library.clear() }
            }
        }.padding(24)
    }
}

@MainActor struct MacPlaybackBar: View {
    @ObservedObject var library: MacLibrary
    private func time(_ seconds: Double) -> String {
        let value = Int(seconds)
        return String(format: "%d:%02d", value / 60, value % 60)
    }
    var body: some View {
        VStack(spacing: 6) {
            HStack {
                Text(library.current?.deletingPathExtension().lastPathComponent ?? "").font(.headline).lineLimit(1)
                Spacer()
                Text(library.note).font(.caption).foregroundStyle(.secondary)
            }
            HStack {
                Text(time(library.progress)).monospacedDigit()
                Slider(value: Binding(get: { library.progress }, set: library.seek),
                       in: 0...max(library.duration, 1)).tint(.pink).accessibilityLabel("Позиция")
                Text(time(library.duration)).monospacedDigit()
            }.font(.caption)
            HStack(spacing: 16) {
                let position = library.index ?? 0
                Button { library.play(position - 1) } label: { Image(systemName: "backward.fill") }
                    .disabled(position == 0).accessibilityLabel("Предыдущий")
                Button { library.toggle() } label: { Image(systemName: library.playing ? "pause.fill" : "play.fill") }
                    .accessibilityLabel(library.playing ? "Пауза" : "Слушать")
                Button { library.play(position + 1) } label: { Image(systemName: "forward.fill") }
                    .disabled(position + 1 >= library.files.count).accessibilityLabel("Следующий")
                Spacer()
                Image(systemName: "speaker.wave.2")
                Slider(value: $library.volume, in: 0...1).frame(width: 114).accessibilityLabel("Громкость плеера")
            }.buttonStyle(.plain).font(.title3)
        }.padding(16)
    }
}
