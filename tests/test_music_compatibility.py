from pathlib import Path
import hashlib
import os
import shutil
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from app.services import music_compatibility as compat
from app.services.music_library import issue_ticket, verify_ticket
from test_music_library import silent_wav


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.file = self.root / ("a" * 32 + ".wav")
        self.file.write_bytes(silent_wav())
        self.track = SimpleNamespace(storage_name=self.file.name, sha256=hashlib.sha256(self.file.read_bytes()).hexdigest(), mime="audio/wav")

    def test_slim_image_passes_compatible_wav_without_subprocess(self):
        with patch.object(compat.shutil, "which", return_value=None), \
                patch.object(compat.subprocess, "Popen", side_effect=AssertionError("not needed")):
            codec, seconds = compat.probe_codec(self.file)
            self.assertEqual(codec, "pcm_s16le")
            self.assertAlmostEqual(seconds, 5)
            self.assertEqual(compat.prepare(self.root, self.track, [codec])["path"], self.file)
            self.file.write_bytes(b"not audio")
            with self.assertRaises(HTTPException) as error:
                compat.probe_codec(self.file)
            self.assertEqual(error.exception.status_code, 415)

    def test_explicit_decoder_is_not_redirected_to_path(self):
        for bad in ("ffmpeg", str(self.root / "missing")):
            with patch.dict(compat.os.environ, {"XASS_FFMPEG":bad}), \
                    patch.object(compat.shutil, "which", side_effect=AssertionError("no fallback")):
                self.assertIsNone(compat.ffmpeg_executable())

    @unittest.skipUnless(os.environ.get("XASS_SLIM_TEST_CODEC") or shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_slim_image_pass_through_and_conversion_without_ffprobe(self):
        from app.services.music_curation import measured_silence
        tool = str(Path(os.environ.get("XASS_SLIM_TEST_CODEC") or shutil.which("ffmpeg")).resolve())
        for i, (encoder, codec, suffix) in enumerate((
                ("aac", "aac", "m4a"), ("alac", "alac", "m4a"), ("libopus", "opus", "ogg"),
                ("libvorbis", "vorbis", "ogg"), ("libmp3lame", "mp3", "mp3"), ("flac", "flac", "flac")), 1):
            with self.subTest(codec=codec):
                source = self.root / (f"{i:032x}." + suffix)
                subprocess.run([tool, "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "sine=frequency=600:sample_rate=48000:duration=2", "-c:a", encoder, str(source)],
                    check=True, timeout=20, stdin=subprocess.DEVNULL, capture_output=True)
                before = source.read_bytes()
                track = SimpleNamespace(storage_name=source.name, sha256=hashlib.sha256(before).hexdigest(),
                                        mime="audio/unknown")
                with patch.dict(compat.os.environ, {"XASS_FFMPEG":tool}), \
                        patch.object(compat.shutil, "which", return_value=None):
                    actual, seconds = compat.probe_codec(source)
                    self.assertEqual(actual, codec)
                    self.assertAlmostEqual(seconds, 2, delta=.15)
                    self.assertEqual(compat.prepare(self.root, track, [codec])["path"], source)
                    bounds = measured_silence(source, seconds, deadline=time.monotonic() + 15)
                    self.assertEqual(bounds["status"], "measured")
                    self.assertAlmostEqual(bounds["effective_duration"], 2, delta=.15)
                    target = "flac" if codec != "flac" else "mp3"
                    result = compat.prepare(self.root, track, [target])
                    final, length = compat.probe_codec(result["path"])
                    self.assertEqual(final, target)
                    self.assertAlmostEqual(length, seconds, delta=.15)
                    self.assertEqual(result["variant"], target)
                    self.assertEqual(source.read_bytes(), before)

    def test_actual_codec_not_extension_selects_conversion(self):
        with patch.object(compat, "probe_codec", return_value=("aac", 2)), patch.object(compat.shutil, "which", return_value=None):
            with self.assertRaises(HTTPException) as error:
                compat.prepare(self.root, self.track, ["pcm_s16le", "flac"])
            self.assertEqual(error.exception.status_code, 503)

    def test_supported_codec_preserves_original_bytes(self):
        with patch.object(compat, "probe_codec", return_value=("pcm_s16le", 2)):
            result = compat.prepare(self.root, self.track, ["pcm_s16le"])
        self.assertEqual(result["path"], self.file)
        self.assertEqual(result["variant"], "")
        self.assertEqual(result["sha256"], self.track.sha256)

    def test_untrusted_path_and_changed_source_rejected_before_subprocess(self):
        with patch.object(compat, "probe_codec") as probe:
            self.track.storage_name = "../../secret.wav"
            with self.assertRaises(ValueError):
                compat.prepare(self.root, self.track, ["flac"])
            self.track.storage_name = self.file.name
            self.track.sha256 = "b" * 64
            with self.assertRaises(HTTPException):
                compat.prepare(self.root, self.track, ["flac"])
            probe.assert_not_called()

    def test_job_limit_fails_bounded_without_queueing(self):
        compat._job.acquire()
        try:
            with patch.object(compat, "probe_codec", return_value=("aac", 2)):
                with self.assertRaises(HTTPException) as error:
                    compat.prepare(self.root, self.track, ["flac"])
            self.assertEqual(error.exception.status_code, 503)
        finally:
            compat._job.release()

    def test_timed_out_conversion_removes_partial_output_and_releases_slot(self):
        with patch.object(compat, "probe_codec", return_value=("aac", 5)), \
                patch.object(compat.shutil, "which", return_value="fixture-ffmpeg"), \
                patch.object(compat.subprocess, "run", side_effect=subprocess.TimeoutExpired("ffmpeg", compat.MAX_SECONDS)):
            with self.assertRaises(HTTPException) as error:
                compat.prepare(self.root, self.track, ["flac"])
        self.assertEqual(error.exception.status_code, 415)
        self.assertEqual(list((self.root / "compatible-audio").iterdir()), [])
        self.assertTrue(compat._job.acquire(blocking=False))
        compat._job.release()

    def test_variant_is_signed_and_credential_bound(self):
        settings = SimpleNamespace(bot_token="test", setup_api_key="fixture", pwa_session_generation_path=str(self.root / "generation"))
        token = issue_ticket(settings, 2, purpose="agent", binding="a" * 64, variant="flac")
        value = verify_ticket(settings, token, 2, purposes=("agent",))
        self.assertEqual((value["variant"], value["b"]), ("flac", "a" * 64))
        self.assertIsNone(verify_ticket(settings, token, 2, purposes=("listen",)))
        with self.assertRaises(ValueError):
            issue_ticket(settings, 2, purpose="agent", variant="../../evil")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe not installed")
    def test_real_transcode_is_complete_cached_and_preserves_original(self):
        before = self.file.read_bytes()
        result = compat.prepare(self.root, self.track, ["flac"])
        self.assertEqual(compat.probe_codec(result["path"])[0], "flac")
        self.assertEqual(self.file.read_bytes(), before)
        again = compat.prepare(self.root, self.track, ["flac"])
        self.assertEqual(result["sha256"], again["sha256"])
        self.assertEqual(list((self.root / "compatible-audio").glob("*.flac")), [result["path"]])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe not installed")
    def test_real_aac_alac_and_opus_prepare_for_flac_only_receiver(self):
        # Synthetic non-silent fixtures exercise the actual requested codecs,
        # not an extension rename or a mocked ffmpeg process.
        for index, (encoder, codec, suffix, mime) in enumerate([
            ("aac", "aac", "m4a", "audio/mp4"),
            ("alac", "alac", "m4a", "audio/mp4"),
            ("libopus", "opus", "ogg", "audio/ogg"),
        ], start=1):
            with self.subTest(codec=codec):
                source = self.root / (f"{index:032x}." + suffix)
                subprocess.run([shutil.which("ffmpeg"), "-nostdin", "-v", "error", "-y",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
                    "-c:a", encoder, str(source)], check=True, timeout=20,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                before = source.read_bytes()
                track = SimpleNamespace(storage_name=source.name,
                    sha256=hashlib.sha256(before).hexdigest(), mime=mime)
                actual, duration = compat.probe_codec(source)
                self.assertEqual(actual, codec)
                prepared = compat.prepare(self.root, track, ["flac"])
                converted, converted_duration = compat.probe_codec(prepared["path"])
                self.assertEqual(converted, "flac")
                self.assertLess(abs(duration - converted_duration), .1)
                self.assertNotEqual(source, prepared["path"])
                self.assertEqual(source.read_bytes(), before)
                self.assertEqual(prepared["variant"], "flac")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe not installed")
    def test_real_mp3_only_receiver_gets_complete_fallback(self):
        before = self.file.read_bytes()
        directory = self.root / "compatible-audio"
        directory.mkdir()
        old_cache = directory / (self.track.sha256 + ".mp3")
        old_cache.write_bytes(b"legacy 256k profile must not be reused")
        prepared = compat.prepare(self.root, self.track, ["mp3"])
        codec, duration = compat.probe_codec(prepared["path"])
        self.assertEqual(codec, "mp3")
        self.assertLess(abs(duration - 5), .5)
        self.assertEqual(prepared["mime"], "audio/mpeg")
        self.assertEqual(self.file.read_bytes(), before)
        self.assertNotEqual(prepared["path"], old_cache)
        result = subprocess.run([shutil.which("ffprobe"), "-v", "error", "-select_streams", "a:0",
            "-show_entries", "stream=bit_rate", "-of", "default=noprint_wrappers=1:nokey=1",
            str(prepared["path"])], check=True, capture_output=True, text=True, timeout=10)
        self.assertEqual(int(result.stdout.strip()), 320000)


if __name__ == "__main__":
    unittest.main()
