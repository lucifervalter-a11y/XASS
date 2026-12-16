"""Private rehearsal of the exact signed-off application ZIP; no source writes or network."""
from contextlib import closing
from pathlib import Path
import asyncio
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from unittest.mock import AsyncMock, patch

def run(directory):
    base=directory.parent
    bundle=directory/"XASS-original.zip"
    config=json.loads((directory/"XASS-22-Original-Web-DSM.yaml").read_bytes())["services"]["web"]
    env=config["environment"]
    assert hashlib.sha256(bundle.read_bytes()).hexdigest()==env["XASS_CODE"]
    os.environ.update(env)
    sys.path.insert(0,str(bundle))
    from deploy.synology import original_runtime as runtime, live
    assert str(bundle) in str(runtime.__file__)
    old=Path.cwd()
    stage=base/"staged"
    pins=tuple(env[k] for k in ("XASS_BASE_DB","XASS_BASE_INDEX","XASS_BASE_MANIFEST"))
    live.verify_inputs(stage,pins)
    logging.disable(logging.CRITICAL)
    with tempfile.TemporaryDirectory(prefix="xass-original-",dir=stage.parent) as work:
        root=Path(work)/"telegram"
        (root/"data/media").mkdir(parents=True)
        for name in live.PINS:
            shutil.copyfile(stage/name,root/name)
        shutil.copytree(stage/"data/music-library",root/"data/music-library")
        with closing(sqlite3.connect(root/live.DB)) as db:
            owner=db.execute("select notify_chat_id from app_config where id=1").fetchone()[0]
            assert owner and type(owner) is int
            (root/live.MARKER).write_text(live.signature(pins,owner),encoding="ascii")
        try:
            app=runtime.webapp(root,pins,bundle,base/"redvps-web/XASS-public-20261215.zip",
                               env["XASS_PUBLIC_SHA256"],env["XASS_BOT_ID"])
            from app import main
            from app.services import owner_archive
            from app.db import engine, SessionLocal, init_db
            assert str(bundle) in str(main.__file__)
            async def synthetic():
                await init_db()
                preview = main.app.state.projects_publication.preview()
                assert preview["ok"] and preview["revision"]
                print("Published snapshot preview:", len(preview["projects"]), "project(s)")
                for resource in ("README.md", "xass_monitor.py", "xass-monitor.service"):
                    response = await main.monitor_file(resource, user=None)
                    assert response.status_code == 200 and len(response.body) > 40
                print("Linux monitor: 3 files packaged")
                async with engine.begin() as conn:
                    await conn.exec_driver_sql("""INSERT INTO business_connections
                    (connection_id,user_id,user_chat_id,can_reply,is_enabled,created_at,updated_at)
                    VALUES('test-only',?,?,0,1,datetime('now'),datetime('now'))""",(owner,owner))
                async with SessionLocal() as db:
                    start=time.monotonic()
                    await owner_archive.summary(db,owner)
                    print("Cold legacy index (s)",round(time.monotonic()-start,2))
                await runtime.smoke(app)
            async def deny(*args,**kw):
                raise AssertionError("unexpected external connection")
            with patch.object(main, "_public_site_status", AsyncMock(return_value={"available":True,"status":"online"})), \
                 patch("asyncio.BaseEventLoop.create_connection",deny):
                async def guarded():
                    try:
                        await synthetic()
                    finally:
                        await engine.dispose()
                asyncio.run(guarded())
        finally:
            os.chdir(old)

if __name__=="__main__":
    run(Path(sys.argv[1]).absolute())
