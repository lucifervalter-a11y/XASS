"""Exercise the actual packaged XASS bridge with a loopback-only fake catalogue.

No real XASS connection, credentials, audio, listener on the LAN or user profile.
In --preview mode keep the *test server* alive briefly for manual WinUI QA.
"""
import argparse
import json
from pathlib import Path
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
import importlib.util

spec = importlib.util.spec_from_file_location('frozen_check', Path(__file__).with_name('test_frozen_runtime.py'))
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)

SAMPLE = 'ag_' + 'loopback-only-test'
COUNT = 135


class Catalog(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        target = urlsplit(self.path)
        if (self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}" or
                target.path != "/agent/music/library" or self.headers.get("X-Api-Key") != SAMPLE):
            self.send_error(404)
            return
        args = parse_qs(target.query)
        query = args.get("q", [""])[0]
        if query in {"401", "403", "503"}:
            self.send_error(int(query), "private-response-fixture")
            return
        offset = int(args["offset"][0])
        titles = ["Демо · Трек %03d" % (i + 1) for i in range(COUNT)]
        filtered = [s for s in titles if query.lower() in s.lower()]
        rows = [dict(id=titles.index(s) + 1, title=s, artist="Тестовый исполнитель",
                     album="Проверка прокрутки", duration=160)
                for s in filtered[offset:offset+100]]
        next_offset = offset + len(rows)
        data = json.dumps(dict(tracks=rows, offset=offset, total=len(filtered),
                              has_more=next_offset < len(filtered), next_offset=next_offset)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def run(package, preview=False):
    helper = package / "runtime/XASS.NativeHelper.exe"
    src = package / "pc_client"
    with tempfile.TemporaryDirectory(prefix="xass-library-test-") as directory, \
            ThreadingHTTPServer(("127.0.0.1", 0), Catalog) as server:
        root = Path(directory)
        data = root / "data"
        data.mkdir()
        (data / "config.json").write_text(json.dumps({
            "server_url": f"http://127.0.0.1:{server.server_port}",
            "source_name": "XASS Demo", "source_type": "PC_AGENT", "api_key": SAMPLE
        }), encoding="utf-8")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def catalog(query="", offset=0):
            answer, = checks.exercise(helper, src, data, "agent-bridge", [
                {"action": "catalog", "query": query, "offset": offset}
            ])
            public = json.dumps(answer)
            if SAMPLE in public or "private-response-fixture" in public:
                raise RuntimeError("Unexpected private data in response")
            return answer

        try:
            head = catalog()["result"]
            assert head["total"] == COUNT and len(head["tracks"]) == 100
            tail = catalog(offset=head["next_offset"])["result"]
            assert len(tail["tracks"]) == 35 and tail["next_offset"] is None
            assert catalog("132")["result"]["tracks"][0]["id"] == 132
            for status in ("401", "403"):
                failure = catalog(status)
                assert failure["ok"] is False and failure.get("code") == "pairing_required"
            transient = catalog("503")
            assert transient["ok"] is False and transient.get("code") != "pairing_required"
            print("Passed: 100 + 35 rows, search, 401/403/503 classification.", flush=True)
            if preview:
                print("XASS_NATIVE_TEST_ROOT=" + str(root), flush=True)
                threading.Event().wait(360)
        finally:
            server.shutdown()
            thread.join(3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--installed", type=Path, required=True)
    parser.add_argument("--preview", action="store_true")
    options = parser.parse_args()
    run(options.installed.resolve(strict=True), options.preview)
