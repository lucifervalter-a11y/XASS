"""Run against the extracted Debian package on a disposable Xvfb display.

No network, desktop credentials or sound output. GStreamer reads only generated
local PCM silence. Require actual end-of-stream, not just a successful launch.
"""
from pathlib import Path
import os
import runpy
import sys
import tempfile
import time
import traceback
import wave

os.environ["GTK_A11Y"] = "none"
os.environ["GST_AUDIO_SINK"] = "fakesink"
os.environ["GSK_RENDERER"] = "cairo"
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gst", "1.0")
from gi.repository import Gio, GLib, Gtk, Gst


def check(executable):
    assert sys.platform == "linux" and not sys.flags.optimize
    # GObject creates a type using the module's name. runpy's default
    # '<run_path>' is not a valid GType prefix.
    probe = runpy.run_path(str(executable), run_name="xass_studio_check")
    Gst.init(None)
    # No real audio sink on the temporary runner.
    factory = Gst.ElementFactory.find("fakesink")
    assert factory is not None
    factory.set_rank(Gst.Rank.PRIMARY + 100)
    results = []
    deadline = time.monotonic() + 22

    with tempfile.TemporaryDirectory() as work:
        sources = []
        for name in ("Тест 01.wav", "Second track.wav"):
            sound = Path(work) / name
            with wave.open(str(sound), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(16000)
                w.writeframes(bytes(32000))
            sources.append(Gio.File.new_for_path(str(sound)))

        def reject_network(*_a, **_kw):
            results.append("unexpected network call")
            raise AssertionError(results[-1])

        def inspect():
            app = Gio.Application.get_default()
            try:
                assert time.monotonic() < deadline, "No end of stream"
                assert app and app.window and app.window.get_visible()
                if not results:
                    assert app.window.get_title() == "XASS"
                    assert not app.connect_pc.get_sensitive()
                    assert not app.send.get_visible()
                    app.session.request = reject_network
                    app.consent.set_active(True)
                    assert app.connect_pc.get_sensitive()
                    app.consent.set_active(False)
                    assert not app.connect_pc.get_sensitive()
                    assert not app.prev.get_sensitive() and not app.next.get_sensitive()
                    app.files = sources
                    app.play(0)
                    assert app.position == 0 and app.next.get_sensitive()
                    assert app.controls.get_media_stream() == app.stream
                    assert not app.prev.get_sensitive()
                    assert sources[0].get_basename() in app.now.get_text()
                    results.append("started")
                elif app.stream.get_error():
                    raise RuntimeError("GTK could not play generated PCM")
                elif app.position == 1 and app.stream.get_ended():
                    assert sources[1].get_basename() in app.now.get_text()
                    assert app.prev.get_sensitive() and not app.next.get_sensitive()
                    app.clear()
                    assert not app.consent.get_active() and not app.session.key
                    results.append("finished")
                    app.window.close()
                    return GLib.SOURCE_REMOVE
                return GLib.SOURCE_CONTINUE
            except Exception:
                results.append(traceback.format_exc())
                if app:
                    app.quit()
                return GLib.SOURCE_REMOVE

        GLib.timeout_add(100, inspect)
        # Gtk.Application.run(None) consumes sys.argv. The .deb path is an
        # argument of this test, not a document to open in the application.
        original_args, sys.argv = sys.argv, [str(executable)]
        try:
            code = probe["main"]()
        finally:
            sys.argv = original_args
        assert code == 0 and results == ["started", "finished"], results
        print("OK: Linux Studio, status consent, audio controls, two local files, next and end")


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve(strict=True))
