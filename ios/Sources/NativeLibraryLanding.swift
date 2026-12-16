import SwiftUI

/// The API orders the library by added date, then by id. Do not group or
/// re-sort here: a single without album tags must still have its own tile.
enum LibraryLanding {
    static func usesGrid(filter: String, query: String, songs: Bool) -> Bool {
        !songs && filter == "all" && query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    static func subtitle(_ track: LibraryTrack) -> String {
        for raw in [track.artist, track.album] {
            let value = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            if !value.isEmpty { return value }
        }
        return "Моя коллекция"
    }
}

@MainActor struct LibraryDirectory: View {
    @Binding var filter: String
    @Binding var route: String?
    @Binding var songs: Bool
    @Environment(\.dynamicTypeSize) private var textSize
    private let rose = Color(red: 1, green: 0.22, blue: 0.38)

    var body: some View {
        VStack(spacing: 0) {
            item("Плейлисты", "music.note.list", "nativePlaylists") { filter = "playlists" }
            item("Исполнители", "music.mic", "nativeArtists") { route = "artists" }
            item("Альбомы", "square.stack", "nativeAlbums") { route = "albums" }
            item("Песни", "music.note", "nativeSongs") { songs = true }
            item("Избранное", "star", "nativeFavorites") { filter = "favorites" }
            item("Загруженные", "arrow.down.circle", "nativeDownloaded") { route = "downloads" }
        }
    }

    private func item(_ title: String, _ symbol: String, _ id: String,
                      action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 10) {
                Image(systemName: symbol).font(.title3.weight(.medium))
                    .foregroundStyle(rose).frame(width: 30).accessibilityHidden(true)
                Text(title).font(.body).foregroundStyle(.primary)
                Spacer(minLength: 4)
                Image(systemName: "chevron.right").font(.footnote.weight(.semibold))
                    .foregroundStyle(.tertiary).accessibilityHidden(true)
            }
            .padding(.vertical, textSize.isAccessibilitySize ? 12 : 5)
            .frame(minHeight: 48).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title)
        .accessibilityIdentifier(id)
        .overlay(alignment: .bottom) { Divider().padding(.leading, 40) }
    }
}

@MainActor struct LibraryArtworkTile: View {
    let store: NativeStore
    let track: LibraryTrack
    let busy: Bool
    let listen: () -> Void
    let actions: () -> Void
    @Environment(\.dynamicTypeSize) private var textSize

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            Button(action: listen) {
                Color.clear.aspectRatio(1, contentMode: .fit)
                    .overlay { TrackArtwork(store: store, trackID: track.id, radius: 11) }
                    .overlay(alignment: .bottomLeading) {
                        if track.favorite {
                            Image(systemName: "star.fill")
                                .font(.footnote.weight(.semibold)).foregroundStyle(.white)
                                .frame(width: 28, height: 28)
                                .background(.black.opacity(0.55), in: Circle()).padding(8)
                        }
                    }
                    .contentShape(Rectangle())
            }
            .buttonStyle(MusicPressStyle())
            .disabled(busy)
            .accessibilityLabel(track.title + ", " + LibraryLanding.subtitle(track))
            .accessibilityValue(NativeValue.time(track.duration))
            .accessibilityHint("Воспроизвести трек")
            .accessibilityIdentifier("track-\(track.id)")
            HStack(alignment: .top, spacing: 0) {
                Button(action: listen) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(track.title).font(.subheadline.weight(.medium))
                            .lineLimit(textSize.isAccessibilitySize ? 3 : 2)
                        Text(LibraryLanding.subtitle(track)).font(.footnote)
                            .foregroundStyle(.secondary).lineLimit(1)
                    }
                    .multilineTextAlignment(.leading)
                    .frame(maxWidth: .infinity, minHeight: 44, alignment: .topLeading)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(busy)
                .accessibilityHidden(true)
                Button(action: actions) {
                    Image(systemName: "ellipsis").font(.body.weight(.medium))
                        .frame(width: 44, height: 44).contentShape(Rectangle())
                }
                .buttonStyle(.plain).foregroundStyle(.secondary)
                .accessibilityLabel("Действия: \(track.title)")
                .accessibilityIdentifier("track-menu-\(track.id)")
            }
        }
        .contextMenu {
            Button(action: listen) { Label("Слушать", systemImage: "play.fill") }.disabled(busy)
            Button(action: actions) { Label("Действия с треком", systemImage: "ellipsis.circle") }
        }
    }
}
