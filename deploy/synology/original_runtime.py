"""Start original XASS code on a verified NAS installation, without importing .env."""
from __future__ import annotations

import asyncio
from contextlib import closing
import hashlib
import json
import logging
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import sys
import zipfile

from deploy.synology import bots, live, original_site, site_public
from app.services.server_migration import _no_symlinks

SOURCE = Path("/srv/live/telegram")
ROOT = Path("/original")
BUNDLE = ROOT / "XASS-original.zip"


def check(ok):
    if not ok:
        raise RuntimeError("installation_check")


def identity(root, pins):
    check(not (root/".env").exists())
    with closing(sqlite3.connect((root/live.DB).as_uri()+"?mode=ro", uri=True, timeout=15)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        candidates = db.execute("SELECT DISTINCT actor_user_id FROM admin_actions WHERE actor_user_id>0").fetchall()
        found = [x for x, in candidates if live.signature(pins,x)==(root/live.MARKER).read_text("ascii")]
        check(len(found)==1)
        owner = found[0]
    live.validate_instance(root,pins,owner)
    bots.check_owner(root/live.DB,owner)
    return owner


SESSION_KEY = ".xass-session-v2"


def _session_file(fd, size):
    info = os.fstat(fd)
    check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == size)
    if os.name == "posix":
        check(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o600)
    return info


def independent_secret(directory):
    """Keep the per-installation key out of the media/database backup.

    Never reuse the first revision's key: an inherited NAS ACL can ignore
    umask. Enforce and verify owner-only access *before* writing any bytes.
    """
    _no_symlinks(directory)
    check(directory.is_dir())
    if os.name == "posix":
        check(directory.stat().st_uid == os.geteuid())
    key = directory / SESSION_KEY
    _no_symlinks(key)
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(key, os.O_CREAT | os.O_EXCL | os.O_WRONLY | flags, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "wb") as stream:
            if os.name == "posix":
                os.fchmod(fd, 0o600)
            _session_file(fd, 0)
            stream.write(secrets.token_hex(48).encode("ascii"))
            stream.flush()
            os.fsync(fd)
        live.sync_dir(directory)
    with os.fdopen(os.open(key, os.O_RDONLY | flags), "rb") as stream:
        info = _session_file(stream.fileno(), 96)
        secret = stream.read(97)
        check(os.path.samestat(info, key.lstat()))
        check(len(secret) == 96 and all(c in b"0123456789abcdef" for c in secret))
        return secret.decode("ascii")

def site_files(bundle):
    with zipfile.ZipFile(bundle) as z:
        return {key[6:]:z.read(key) for key in z.namelist() if key.startswith("front/")}


def seed(directory,bundle):
    data = directory/"data"
    check(not (directory/".env").exists())
    for name in ("profile","projects","site_config","quotes"):
        target = data/(name+".json")
        check(not target.is_symlink())
        if not target.exists():
            with zipfile.ZipFile(bundle) as z:
                blob = z.read("seed/"+name+".json")
                json.loads(blob)
            with target.open("xb") as f:
                f.write(blob)
                f.flush()
                os.fsync(f.fileno())


def configure(root,pins,bundle,bot_id):
    check(not os.environ.get("BOT_TOKEN") and not os.environ.get("XASS_SEALED_SHA256"))
    check(not any(Path(p).exists() for p in ("/run/xass","/run/vpn","/var/run/docker.sock")))
    owner = identity(root,pins)
    check(int(bot_id)>0)
    os.chdir(root)
    seed(root,bundle)
    os.environ.update(DATABASE_URL="sqlite+aiosqlite:///"+(root/live.DB).as_posix(),
        MUSIC_ROOT=str(root/"data/music-library"), SETUP_API_KEY=independent_secret(root.parent),
        TELEGRAM_MINI_BOT_ID=str(bot_id), TELEGRAM_WORKER_STATUS=str(root.parent/"XASS-status.json"),
        OWNER_USER_ID=str(owner), NOTIFY_CHAT_ID=str(owner), USE_POLLING="false",
        BOT_TOKEN="", TELEGRAM_WEBHOOK_PATH="", TELEGRAM_SECRET_TOKEN="", AGENT_API_KEY="",
        ADMIN_USER_IDS="", AUTHORIZED_USER_IDS="", AGENT_API_KEY_ENABLED="false",
        AGENT_UPDATES_ENABLED="false", HERMES_ENABLED="false", SERVICE_RESTART_MODE="none",
        PROFILE_PUBLIC_URL="https://redvps.site", TIMEZONE="Europe/Moscow", TOP_PROCESSES_LIMIT="0")

def webapp(root,pins,bundle,public,checksum,bot_id):
    configure(root,pins,bundle,bot_id)
    from app.main import app,settings,bot_client
    check(not bot_client and not settings.bot_token and not settings.use_polling)
    check(settings.telegram_mini_bot_id==int(bot_id) and not settings.admin_user_ids and not settings.authorized_user_ids)
    check(settings.database_url==os.environ["DATABASE_URL"] and settings.owner_user_id==int(os.environ["OWNER_USER_ID"]))
    from app.services.public_projects import PublicProjects, add_catalog_entry
    content = site_public.assets(public.read_bytes(),checksum)
    with zipfile.ZipFile(bundle) as z:
        initial_projects = json.loads(z.read("seed/projects.json"))
    if os.environ.get("XASS_CATALOG_WAEVUE") == "1":
        add_catalog_entry(settings, initial_projects)
    app.state.projects_publication = PublicProjects(content,settings,seed=initial_projects)
    return original_site.application(app,content,site_files(bundle),publication=app.state.projects_publication)


async def smoke(app):
    import httpx
    from app.main import SessionLocal, settings, APP_VERSION
    from app.services.owner_archive import summary
    from app.services.pwa_auth import issue_session,COOKIE_NAME
    from app.services.miniapp import MiniAppUser
    from app.db import engine,init_db
    await init_db()
    async with SessionLocal() as db:
        stats = await summary(db,settings.owner_user_id)
    transport=httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport,base_url="https://redvps.site") as web:
        for route in ("/","/projects/","/miniapp.php","/assets/miniapp-network.js","/health"):
            check((await web.get(route)).status_code==200)
        check((await web.get("/api/mini/bootstrap")).status_code==401)
        web.cookies.set(COOKIE_NAME,issue_session(
            MiniAppUser(settings.owner_user_id,"","","",True),settings))
        boot=await web.get("/proxy.php",params={"_p":"/api/mini/bootstrap"})
        check(boot.json()["_s"]==200)
        check(json.loads(boot.json()["_b"])["archive"]["messages"]==stats["messages"])
        for route in ("/api/mini/conversations","/api/mini/site","/api/mini/quotes",
                      "/api/mini/archive/changes?account=-1","/api/mini/server/overview"):
            check((await web.get(route)).json()["ok"] is True)
        from sqlalchemy import select
        from app.music_models import MusicTrack
        async with SessionLocal() as db:
            track=await db.scalar(select(MusicTrack).where(MusicTrack.deleted.is_(False)).limit(1))
        if track:
            ticket=await web.post(f"/api/mini/music/tracks/{track.id}/ticket",json={"purpose":"listen"})
            path=ticket.json()["path"]
            web.cookies.clear()
            part=await web.get("/proxy.php",params={"_binary":1,"_media":1,"_p":path},
                               headers={"Range":"bytes=120-179"})
            check(part.status_code==206 and len(part.content)==60)
            with (Path(settings.music_root)/track.storage_name).open("rb") as f:
                f.seek(120)
                check(f.read(60)==part.content)
    await engine.dispose()
    print(json.dumps({"phase":"original_verified","version":APP_VERSION,"archive":stats["messages"],
                      "audio_range":bool(track),"web_auth":True}),flush=True)


def launch(mode):
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    check(os.geteuid()>0 and all(os.statvfs(p).f_flag & os.ST_RDONLY for p in ("/",ROOT)))
    if mode in ("backup","backup-stage"):
        from deploy.synology import worker_backup
        worker_backup.main(stage_only=mode=="backup-stage")
        return
    pins=tuple(os.environ[k] for k in ("XASS_BASE_DB","XASS_BASE_INDEX","XASS_BASE_MANIFEST"))
    if mode=="telegram":
        check(os.environ.get("XASS_ORIGINAL_PANEL")=="1")
        live.start(bots)
        return
    check(mode in ("verify","web"))
    source = SOURCE
    if mode=="verify":
        from deploy.synology.acceptance import isolated
        isolated()
        import shutil
        check(os.statvfs(SOURCE).f_flag & os.ST_RDONLY)
        source = Path("/tmp/xass-check/telegram")
        (source/"data/music-library").mkdir(parents=True)
        (source/"data/media").mkdir()
        for name in (live.MARKER,live.PINS[1],live.PINS[2]):
            shutil.copyfile(SOURCE/name,source/name)
        with closing(sqlite3.connect((SOURCE/live.DB).as_uri()+"?mode=ro",uri=True,timeout=10)) as src:
            with closing(sqlite3.connect(source/live.DB)) as dst:
                src.backup(dst)
                track=dst.execute("SELECT storage_name FROM music_tracks WHERE deleted=0 ORDER BY id LIMIT 1").fetchone()
                if track:
                    import re
                    check(re.fullmatch(r"[a-z0-9]{32}\.(mp3|wav|flac|ogg|m4a)",track[0]))
                    path=SOURCE/"data/music-library"/track[0]
                    check(not path.is_symlink() and path.stat().st_nlink==1 and path.stat().st_size<=256*1024**2)
                    shutil.copyfile(path,source/"data/music-library"/track[0])
    app=webapp(source,pins,BUNDLE,Path("/web/XASS-public-20261215.zip"),
               os.environ["XASS_PUBLIC_SHA256"],os.environ["XASS_BOT_ID"])
    if mode=="verify":
        asyncio.run(smoke(app))
        return
    import uvicorn
    print(json.dumps({"phase":"original_web","polling":False}),flush=True)
    uvicorn.run(app,host="0.0.0.0",port=8080,loop="asyncio",http="h11",
                ws="none",proxy_headers=False,access_log=False,server_header=False,log_config=None,
                log_level="critical",timeout_keep_alive=5,limit_concurrency=40)
