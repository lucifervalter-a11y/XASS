"""Offline release rehearsal. Only disposable working copies; no bot tokens or remote calls."""
from contextlib import closing
from pathlib import Path
import asyncio
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from unittest.mock import AsyncMock, patch

DB = "data/serverredus.db"
PROOF = "xass-rollback-rehearsal"
TABLES = ("message_logs", "message_revisions", "media_assets", "music_tracks")


def require(ok):
    if not ok:
        raise ValueError("rehearsal failed")


def configuration(directory):
    source = directory / "XASS-original.zip"
    manifest = json.loads((directory / "XASS-22-Original-Web-DSM.yaml").read_bytes())
    env = manifest["services"]["web"]["environment"]
    require(hashlib.sha256(source.read_bytes()).hexdigest() == env["XASS_CODE"])
    pins = tuple(env[k] for k in ("XASS_BASE_DB", "XASS_BASE_INDEX", "XASS_BASE_MANIFEST"))
    return source, env, pins


def fingerprint(database):
    """Fingerprint fields present before the migration, independently of page layout."""
    with closing(sqlite3.connect(database.as_uri()+"?mode=ro", uri=True, timeout=6)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)])
        require(db.execute("PRAGMA foreign_key_check").fetchone() is None)
        result = {}
        for table in TABLES:
            digest, n = hashlib.sha256(), 0
            # Repr is used locally only. No raw fields or hashes are printed.
            for row in db.execute("SELECT * FROM " + table + " ORDER BY id"):
                n += 1
                digest.update(repr(row).encode("utf-8") + b"\n")
            result[table] = (n, digest.digest())
        return result


def launch(directory, root, phase):
    source, env, pins = configuration(directory)
    require(root.parent.parent == directory.parent and root.parent.name.startswith("xass-drill-"))
    require(root.name in {"telegram", "restored"} and (root.parent/".isolated").is_file())
    require(not (root / ".env").exists())
    os.environ.update(env)
    logging.disable(logging.CRITICAL)
    sys.path.insert(0, str(source))
    from deploy.synology import original_runtime as runtime
    require(str(source) in str(runtime.__file__))
    app = runtime.webapp(root, pins, source, directory.parent/"redvps-web/XASS-public-20261215.zip",
                         env["XASS_PUBLIC_SHA256"], env["XASS_BOT_ID"])
    from app import main
    from app.db import engine, init_db, SessionLocal
    from app.services import owner_archive
    from app.models import BusinessConnection
    from app.inbox_models import InboxMessage, InboxVersion
    from sqlalchemy import select
    require(str(source) in str(main.__file__) and not main.bot_client)
    owner = main.settings.owner_user_id

    async def drill():
        await init_db()
        async with SessionLocal() as db:
            if phase == "upgrade":
                require(not await db.scalar(select(BusinessConnection).where(
                    BusinessConnection.connection_id == PROOF)))
                db.add(BusinessConnection(connection_id=PROOF, user_id=owner, user_chat_id=owner, is_enabled=True))
                item = InboxMessage(connection_id=PROOF, account_id=owner, chat_id=555, message_id=1,
                                    sent_at=1700000000, deleted=True, label=PROOF)
                db.add(item)
                await db.flush()
                for n, kind in enumerate(("create", "edit", "delete")):
                    db.add(InboxVersion(item_id=item.id, account_id=owner, event_key="tg:"+str(n),
                                        kind=kind, at=1700000000+n, body=(PROOF+str(n) if n < 2 else None)))
                await db.commit()
            if phase != "baseline":
                history = await owner_archive.thread(db, owner, 555, deleted_only=True)
                probe = [m for m in history["messages"] if m["chat_title"] == PROOF]
                require(len(probe)==1 and probe[0]["text"] == PROOF+"1" and
                        [v["event"] for v in probe[0]["revisions"]] == ["create", "edit", "delete"])
        await runtime.smoke(app)

    async def deny(*args, **kwargs):
        raise AssertionError("unexpected network")
    with patch.object(main, "_public_site_status", AsyncMock(return_value={"available":True,"status":"online"})), \
            patch("asyncio.BaseEventLoop.create_connection", deny):
        try:
            asyncio.run(drill())
        finally:
            asyncio.run(engine.dispose())
    print(phase, "OK")


def run(old, new):
    require(old.parent == new.parent and old != new)
    base = new.parent
    stage = base/"staged"
    bundle, _, pins = configuration(new)
    require(configuration(old)[2] == pins)
    sys.path.insert(0, str(bundle))
    from deploy.synology import live
    live.verify_inputs(stage, pins)
    with tempfile.TemporaryDirectory(prefix="xass-drill-", dir=base) as temp:
        dest=Path(temp)
        (dest/".isolated").touch(exist_ok=False)
        root=dest/"telegram"
        (root/"data/media").mkdir(parents=True)
        for name in live.PINS:
            shutil.copyfile(stage/name, root/name)
        shutil.copytree(stage/"data/music-library", root/"data/music-library")
        with closing(sqlite3.connect(root/DB)) as db:
            owner=db.execute("select notify_chat_id from app_config where id=1").fetchone()[0]
            require(type(owner) is int and owner>0)
            (root/live.MARKER).write_text(live.signature(pins,owner), encoding="ascii")
        def step(directory, working, phase):
            proc=subprocess.run([sys.executable,"-B","-I","-X","utf8",str(Path(__file__).absolute()),
                                 "--isolated",str(directory),str(working),phase],cwd=dest,timeout=240)
            require(proc.returncode==0)
            return fingerprint(working/DB)
        before = step(old,root,"baseline")
        require(step(new,root,"upgrade")==before)
        # Take a consistent snapshot with the new event. Copy it to a new path
        # and verify both an in-place binary rollback and a clean restore.
        saved=dest/"restored"
        shutil.copytree(root,saved,ignore=shutil.ignore_patterns("serverredus.db*"))
        with closing(sqlite3.connect((root/DB).as_uri()+"?mode=ro",uri=True)) as src:
            with closing(sqlite3.connect(saved/DB)) as destdb:
                src.backup(destdb)
        require(fingerprint(saved/DB)==before)
        require(step(old,root,"rollback")==before)
        require(step(new,saved,"restore")==before)
        live.verify_inputs(stage,pins)
        print(json.dumps({"logical_contents_unchanged":True, "sqlite_integrity":True,
                          "counts":{k:v[0] for k,v in before.items()}, "event_survived":True}))


if __name__ == "__main__":
    if len(sys.argv)==5 and sys.argv[1]=="--isolated":
        launch(Path(sys.argv[2]),Path(sys.argv[3]),sys.argv[4])
    elif len(sys.argv)==3:
        run(Path(sys.argv[1]).absolute(),Path(sys.argv[2]).absolute())
    else:
        raise SystemExit("Pass old and new local release directories.")
