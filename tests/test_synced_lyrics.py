"""Synced lyrics service: metadata guesses, LRC → timed lines, provider fallbacks (no network)."""
from __future__ import annotations

import json
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

import httpx

from app.services import synced_lyrics as sl

LRC = "[00:01.00]First line\n[00:04.50]Second line\n[00:07.00]\n[00:10.00]Third"


def transport(routes):
    calls = []

    def handler(request: httpx.Request):
        calls.append((request.url.path, dict(request.url.params)))
        for match, payload in routes:
            if match(request):
                if payload is None:
                    return httpx.Response(404, json={"code": 404})
                return httpx.Response(200, json=payload)
        return httpx.Response(404, json={})
    return httpx.MockTransport(handler), calls


class SyncedLyricsTests(unittest.IsolatedAsyncioTestCase):
    def test_timed_lines_use_next_start_and_blank_rows_as_end(self):
        lines = sl.timed_lines(LRC, 200)
        self.assertEqual([l["text"] for l in lines], ["First line", "Second line", "Third"])
        self.assertEqual(lines[0]["start"], 1.0)
        self.assertEqual(lines[0]["end"], 4.5)
        self.assertEqual(lines[1]["end"], 7.0)
        self.assertEqual(lines[2]["end"], 18.0)

    def test_queries_split_filenames_and_strip_noise(self):
        self.assertEqual(sl.queries("Кино - Группа крови (Official Video)", "Unknown artist")[0], ("Кино", "Группа крови"))
        self.assertEqual(sl.queries("03. Song", "", "Artist - Song.mp3")[0], ("Artist", "Song"))
        self.assertEqual(sl.queries("Numb [Official Audio]", "Linkin Park")[0], ("Linkin Park", "Numb"))

    async def test_exact_get_returns_synced(self):
        mock, calls = transport([(lambda r: r.url.path == "/api/get", {
            "id": 7, "trackName": "Song", "artistName": "Artist", "duration": 200,
            "syncedLyrics": LRC, "plainLyrics": "x",
        })])
        result = await sl.LrclibClient(mock).lookup("Song", "Artist", "", 200)
        self.assertEqual(result["status"], "synced")
        self.assertEqual(len(result["lines"]), 3)
        self.assertEqual(calls[0][1]["duration"], "200")

    async def test_search_fallback_prefers_synced_near_duration(self):
        rows = [
            {"id": 1, "trackName": "Song", "artistName": "Artist", "duration": 320, "syncedLyrics": LRC},
            {"id": 3, "trackName": "Song", "artistName": "Artist", "duration": 201, "syncedLyrics": LRC},
        ]
        mock, _ = transport([(lambda r: r.url.path == "/api/get", None), (lambda r: r.url.path == "/api/search", rows)])
        result = await sl.LrclibClient(mock).lookup("Song", "Artist", "", 200)
        self.assertEqual(result["source_id"], 3)

    async def test_search_rejects_substring_title_and_artist(self):
        rows = [
            {"id": 1, "trackName": "Song Remix", "artistName": "Artist", "duration": 200, "syncedLyrics": LRC},
            {"id": 2, "trackName": "Song", "artistName": "Artist Project", "duration": 200, "syncedLyrics": LRC},
            {"id": 3, "trackName": "My Song", "artistName": "Artist", "duration": 200, "syncedLyrics": LRC},
        ]
        mock, _ = transport([(lambda r: r.url.path == "/api/get", None), (lambda r: r.url.path == "/api/search", rows)])
        result = await sl.LrclibClient(mock).lookup("Song", "Artist", "", 200)
        self.assertEqual(result["status"], "not_found")
        self.assertEqual(result["lines"], [])

    async def test_exact_get_rejects_wrong_recording_and_late_timestamps(self):
        wrong = {"id": 7, "trackName": "Another Song", "artistName": "Someone Else", "duration": 400,
                 "syncedLyrics": "[05:00.00]Wrong words"}
        mock, _ = transport([(lambda r: r.url.path == "/api/get", wrong),
                             (lambda r: r.url.path == "/api/search", [])])
        result = await sl.LrclibClient(mock).lookup("Song", "Artist", "", 99)
        self.assertEqual(result["status"], "not_found")
        self.assertEqual(result["lines"], [])

        late = {"id": 8, "trackName": "Song", "artistName": "Artist", "duration": 99,
                "syncedLyrics": "[05:00.00]Wrong words"}
        mock, _ = transport([(lambda r: r.url.path == "/api/get", late)])
        result = await sl.LrclibClient(mock).lookup("Song", "Artist", "", 99)
        self.assertEqual(result["status"], "not_found")

    async def test_variant_and_conflicting_search_rows_are_not_guessed(self):
        plain = {"id": 2, "trackName": "Song", "artistName": "Artist", "duration": 200,
                 "plainLyrics": "one version"}
        synced = {"id": 3, "trackName": "Song", "artistName": "Artist", "duration": 200,
                  "syncedLyrics": LRC}
        mock, _ = transport([(lambda r: r.url.path == "/api/get", None),
                             (lambda r: r.url.path == "/api/search", [plain, synced])])
        result = await sl.LrclibClient(mock).lookup("Song", "Artist", "", 200)
        self.assertEqual(result["status"], "not_found")

        remaster = {"id": 4, "trackName": "Song", "artistName": "Artist", "duration": 200,
                    "syncedLyrics": LRC}
        mock, _ = transport([(lambda r: r.url.path == "/api/get", remaster),
                             (lambda r: r.url.path == "/api/search", [remaster])])
        result = await sl.LrclibClient(mock).lookup("Song (Remastered 2020)", "Artist", "", 200)
        self.assertEqual(result["status"], "not_found")

    async def test_provider_body_is_bounded(self):
        def huge(_request):
            return httpx.Response(200, content=b"{" + b"x" * (1024 * 1024 + 32) + b"}",
                                  headers={"content-type": "application/json"})
        result = await sl.LrclibClient(httpx.MockTransport(huge)).lookup("Song", "Artist", "", 200)
        self.assertEqual(result["status"], "unavailable")

    def test_exact_alignment_never_splits_segments_or_overwrites_a_different_recording(self):
        pc = {"lines": [{"start": .4, "end": 1.8, "text": "Первая строка"},
                        {"start": 4.1, "end": 5.2, "text": "вторая строка"}]}
        text = "Первая строка!\nВторая строка."
        for item in ({"text": text, "disabled": True}, {"text": text, "synced": True},
                     {"text": text, "lines": [{"time": 0.1, "text": text}]},
                     {"text": text, "status": "instrumental"}, {"text": 4},
                     {"text": "Первая строка!\nВторая строка в другой версии."},
                     {"text": "Первая строка!\nВторая строка.\nВторая строка."},
                     {"text": "Первая\nстрока вторая строка"},
                     {"text": "Первая строка вторая строка"},
                     {"text": "Первая строка"}, {"text": text + "!" * 501},
                     {"text": "[00:01]Первая строка\nВторая строка."}):
            with self.subTest(reference=str(item)[:80]):
                self.assertIs(sl.match_measured_text(pc, catalog=item), pc)
        for start in (1, float("nan"), -1, True):
            invalid = {"lines": [pc["lines"][0], dict(pc["lines"][1], start=start)]}
            self.assertIs(sl.match_measured_text(invalid, owner={"text": text}), invalid)

    def test_exact_alignment_keeps_real_silence_repetitions_and_source_priority(self):
        pc = {"lines": [{"start": 1, "end": 5, "text": "Над рекой"},
                        {"start": 10, "end": 16, "text": "свет"},
                        {"start": 16, "end": 20, "text": "Свет"}]}
        plain = {"text": "Над рекой...\r\nСвет!\r\nСвет!"}
        for source in ("owner", "embedded", "catalog", "cached"):
            value = sl.match_measured_text(pc, **{source: plain})
            self.assertEqual(value["aligned_text_source"], source if source != "cached" else "catalog")
            self.assertEqual([r["pause_before"] for r in value["lines"]], [1, 5, 0])
            self.assertEqual([r["start"] for r in value["lines"]], [1, 10, 16])
            self.assertEqual([r["end"] for r in value["lines"]], [5, 16, 20])
            self.assertEqual(value["text"], "Над рекой...\nСвет!\nСвет!")
        self.assertNotIn("aligned_text_source", pc)
        self.assertEqual(pc["lines"][1]["text"], "свет")
        backup = {"text": "над рекой\nСвет\nСвет"}
        aligned = sl.match_measured_text(pc, owner=plain, embedded=backup, catalog=backup)
        self.assertEqual(aligned["aligned_text_source"], "owner")
        fallback = sl.match_measured_text(pc, owner=dict(plain, disabled=True), embedded=backup)
        self.assertEqual(fallback["aligned_text_source"], "embedded")

    async def test_plain_catalog_match_is_only_used_when_no_measured_catalog_lines_are_available(self):
        track = SimpleNamespace(id=42, title="T", artist="A", album="", duration=30, filename="t.mp3", sha256="d" * 64)
        pc = {"lines": [{"start": .4, "end": 1.8, "text": "Первая строка"}]}
        cached = {"status": "plain", "text": "Первая строка!", "source": "lrclib", "synced": False, "lines": []}
        client = SimpleNamespace(lookup=unittest.mock.AsyncMock(return_value=cached))
        result = await sl.resolve(track, owner=None, embedded=None, enrichment=None, cache=sl.LyricsCache(None),
                                  client=client, transcription=pc, refresh=True)
        self.assertEqual(result["source"], "pc_transcription")
        self.assertEqual(result["aligned_text_source"], "catalog")
        self.assertEqual(result["lines"], [{"text": cached["text"], "start": .4, "end": 1.8, "pause_before": .4}])
        synced = {"text": "Verified", "synced": True, "lines": [{"time": 3.0, "text": "Verified"}]}
        result = await sl.resolve(track, owner=cached, embedded=synced, enrichment=None, cache=sl.LyricsCache(None),
                                  client=client, transcription=pc, refresh=True)
        self.assertEqual(result["source"], "embedded")
        self.assertNotIn("aligned_text_source", result)
        self.assertEqual(result["lines"][0]["start"], 3.0)

    async def test_finished_transcription_beats_instrumental_catalog(self):
        track = SimpleNamespace(id=9, title="Song", artist="Artist", album="", duration=200, filename="a.mp3", sha256="1" * 64)
        instrumental = {"status": "instrumental", "synced": False, "lines": [], "text": "", "source": "lrclib"}
        pc = {"lines": [{"start": 1.0, "end": 2.0, "text": "слова"}]}
        client = SimpleNamespace(lookup=unittest.mock.AsyncMock(return_value=instrumental))
        value = await sl.resolve(track, owner=None, embedded=None, enrichment=None, cache=sl.LyricsCache(None),
                                  client=client, transcription=pc, refresh=True)
        self.assertEqual(value["source"], "pc_transcription")
        self.assertEqual(value["lines"][0]["text"], "слова")
        plain = await sl.resolve(track, owner=None, embedded=None, enrichment=None, cache=sl.LyricsCache(None),
                                  client=client, refresh=True)
        self.assertEqual(plain["status"], "instrumental")

    async def test_network_failure_is_unavailable_not_crash(self):
        def boom(request):
            raise httpx.ConnectError("down")
        result = await sl.LrclibClient(httpx.MockTransport(boom)).lookup("Song", "Artist", "", 200)
        self.assertEqual(result["status"], "unavailable")

    async def test_resolve_prefers_owner_sync_and_caches_provider(self):
        track = SimpleNamespace(id=5, title="Song", artist="Artist", album="", duration=200, filename="a.mp3", sha256="0" * 64)
        owner = {"text": "a", "synced": True, "lines": [{"time": 2.0, "text": "Mine"}], "source": "on_device_transcription"}
        with tempfile.TemporaryDirectory() as folder:
            cache = sl.LyricsCache(Path(folder))
            mock, calls = transport([(lambda r: r.url.path == "/api/get", {
                "id": 7, "trackName": "Song", "artistName": "Artist", "duration": 200,
                "syncedLyrics": LRC,
            })])
            client = sl.LrclibClient(mock)
            value = await sl.resolve(track, owner=owner, embedded=None, enrichment=None, cache=cache, client=client)
            self.assertEqual(value["lines"][0]["text"], "Mine")
            self.assertEqual(calls, [])
            value = await sl.resolve(track, owner=None, embedded=None, enrichment=None, cache=cache, client=client)
            self.assertTrue(value["synced"])
            count = len(calls)
            sl._memory.clear()
            again = await sl.resolve(track, owner=None, embedded=None, enrichment=None, cache=cache, client=client)
            self.assertEqual(again["lines"], value["lines"])
            self.assertEqual(len(calls), count, "disk cache must avoid a second provider call")
            self.assertTrue(json.loads((Path(folder) / "5.json").read_text())["synced"])


if __name__ == "__main__":
    unittest.main()
