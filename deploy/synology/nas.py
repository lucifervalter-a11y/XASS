"""Launch pinned XASS modules from a read-only offline dependency pack."""
from pathlib import Path
import hashlib
import json
import os
import runpy
import sys
import platform
import subprocess

BASE = Path(__file__).absolute().parent


def setup():
    if (sys.platform != "linux" or sys.version_info[:2] != (3, 12) or platform.machine() != "x86_64"
            or os.geteuid() == 0):
        raise SystemExit("Require non-root x86_64 Linux container and Python 3.12")
    os.umask(0o077)
    expected = os.environ.get("XASS_PACK_INDEX", "")
    manifest = (BASE / "bundle-index.json").read_bytes()
    if not expected or hashlib.sha256(manifest).hexdigest() != expected:
        raise SystemExit("Invalid installation manifest")
    listed = json.loads(manifest)
    if not listed or listed.get("nas.py") != hashlib.sha256(Path(__file__).read_bytes()).hexdigest():
        raise SystemExit("Invalid launcher")
    actual = set()
    for path in BASE.rglob("*"):
        if path.is_symlink():
            raise SystemExit("Unexpected link")
        if path.is_dir():
            continue
        rel = path.relative_to(BASE).as_posix()
        if rel == "bundle-index.json":
            continue
        if not path.is_file() or rel not in listed:
            raise SystemExit("Unexpected file in code directory")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != listed[rel]:
                raise SystemExit("File integrity error")
        actual.add(rel)
    if actual != set(listed):
        raise SystemExit("Missing file in code directory")
    sys.path[:0] = [str(BASE), str(BASE / "lib")]
    os.environ["XASS_FFMPEG"] = str(BASE / "lib/imageio_ffmpeg/binaries/ffmpeg-linux-x86_64-v7.0.2")
    os.environ["SSL_CERT_FILE"] = str(BASE / "lib/certifi/cacert.pem")


def main():
    setup()
    entry = sys.argv.pop(1)
    if entry == "worker-backup":
        if len(sys.argv) != 1:
            raise SystemExit("No backup arguments allowed")
        from deploy.synology import worker_backup
        worker_backup.main()
        return
    if entry in ("vpn-key", "vpn-serve", "vpn-health"):
        if len(sys.argv) != 1:
            raise SystemExit("No VPN arguments allowed")
        from deploy.synology import mihomo_worker
        mihomo_worker.main(entry)
        return
    if entry == "check-mihomo":
        from deploy.synology import mihomo_check
        mihomo_check.main()
        return
    if entry == "check-telegram-route":
        from deploy.synology import telegram_route_check
        telegram_route_check.main()
        return
    if entry == "check-https-route":
        if len(sys.argv) != 2 or sys.argv[1] not in ("telegram", "discord"):
            raise SystemExit("Select telegram or discord")
        from deploy.synology import telegram_route_check
        telegram_route_check.main(https_service=sys.argv.pop(1))
        return
    if entry in ("accept", "key"):
        from deploy.synology import acceptance
        acceptance.isolated()
        if entry == "accept":
            # Use this module instance as the verified launcher for the smoke test.
            sys.modules["nas"] = sys.modules[__name__]
            acceptance.main()
            return
        if len(sys.argv) != 1:
            raise SystemExit("No key arguments allowed")
        from deploy.synology.credentials import setup_key
        try:
            print(json.dumps({"public_x25519": setup_key(Path("/run/xass"))}), flush=True)
        except Exception as exc:
            print(json.dumps({"key_error": type(exc).__name__}), flush=True)
            raise SystemExit(1)
        return
    if entry == "smoke":
        import discord
        import nacl
        import davey
        import sqlalchemy
        from app.main import app, bot_client
        from app.db import register_models
        from deploy.discord_voice_bot import create_bot
        from app.services.integration_route import Route
        from deploy.synology import intake
        register_models()
        # Offline command-tree validation only. Never log in or open a socket.
        if bot_client or not app or not create_bot(route=Route("https://127.0.0.1:1")).tree.get_command("music"):
            raise SystemExit("Unexpected bot state")
        subprocess.run([os.environ["XASS_FFMPEG"], "-version"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        print("XASS_OFFLINE_SMOKE_OK")
        return
    scripts = {"restore": "deploy/synology/intake.py", "bots": "deploy/synology/bots.py"}
    if entry not in scripts:
        raise SystemExit("Unknown entry point")
    runpy.run_path(str(BASE / scripts[entry]), run_name="__main__")


if __name__ == "__main__":
    main()
