"""Short local preview on synthetic records only, isolated from Telegram and live state."""
from pathlib import Path
import tempfile
import asyncio
import sys
import os
import json
import hashlib
import io
import wave
import secrets
import logging
from unittest.mock import AsyncMock
from contextlib import asynccontextmanager
import zipfile

def run(root, bundle, port):
    sys.path.insert(0,str(bundle))
    os.chdir(root)
    os.environ.update(DATABASE_URL="sqlite+aiosqlite:///"+(root/"test.db").as_posix(),OWNER_USER_ID="101",
        TELEGRAM_MINI_BOT_ID="99999",TELEGRAM_BOT_USERNAME="redusadminbot",USE_POLLING="false",
        BOT_TOKEN="",SETUP_API_KEY=secrets.token_urlsafe(40),HERMES_ENABLED="false",AGENT_API_KEY_ENABLED="false",
        TELEGRAM_WORKER_STATUS=str(root/"XASS-status.json"),PROFILE_PUBLIC_URL="https://redvps.site",
        MUSIC_ROOT=str(root/"music"),AUTHORIZED_USER_IDS="",ADMIN_USER_IDS="",TELEGRAM_WEBHOOK_PATH="",
        TOP_PROCESSES_LIMIT="0",AGENT_UPDATES_ENABLED="false")
    from deploy.synology import original_runtime,original_site,site_public
    import uvicorn
    from app import main
    from app.services import pwa_auth, miniapp
    from app.db import engine, init_db, SessionLocal
    from app.services.app_config import get_or_create_app_config
    from deploy.synology.status import payload
    from app.models import BusinessConnection, AccessGrant
    from app.inbox_models import InboxPreferences
    from app.inbox_models import InboxMessage, InboxVersion
    from app.music_models import MusicTrack, MusicEnrichment
    from datetime import datetime
    if bundle.is_dir():
        files={name:(bundle/name).read_bytes() for name in original_site.FIXED}
        files["miniapp.php"]=files["miniapp.php"].split(b"\n",1)[1].replace(
            b'src="https://telegram.org/js/telegram-web-app.js"',b'data-local="1"')
        for path in (bundle/"assets").iterdir():
            name="assets/"+path.name
            if original_site.ASSET.fullmatch(name) and path.is_file() and not path.is_symlink():
                files[name]=path.read_bytes()
    else:
        files=original_runtime.site_files(bundle)
    files["miniapp.php"]=files["miniapp.php"].replace(b'async src="https://telegram.org/js/telegram-web-app.js"',b'data-local="1"')
    main._public_site_status=AsyncMock(return_value={"available":True,"status":"online"})
    assert not main.bot_client and main.settings.owner_user_id==101 and "test.db" in main.settings.database_url
    assert not main.settings.xass_ollama_enabled and not main.settings.xass_hermes_chat_enabled
    site_public.HOSTS.add(f"127.0.0.1:{port}".encode())
    (root/"XASS-status.json").write_text(json.dumps(payload("online")))
    @asynccontextmanager
    async def life(app):
        await init_db()
        main.ensure_data_dirs()
        async with SessionLocal() as db:
            await get_or_create_app_config(db,main.settings)
            # Silent, locally synthesized fixture: no personal recordings or
            # upstream lyric lookups. Artwork is the bundled XASS icon.
            raw = io.BytesIO()
            with wave.open(raw, "wb") as silent:
                silent.setparams((1, 2, 8000, 0, "NONE", "NONE"))
                silent.writeframes(bytes(8000*2*75))
            samples = raw.getvalue()
            filename = "a"*32 + ".wav"
            folder = Path(main.settings.music_root)
            folder.mkdir(exist_ok=True, parents=True)
            (folder/filename).write_bytes(samples)
            db.add(MusicTrack(id=1, title="Проверка воспроизведения", artist="XASS Studio", album="Локальный тест",
                filename="silent.wav", storage_name=filename, mime="audio/wav", size=len(samples),
                duration=75, sha256=hashlib.sha256(samples).hexdigest()))
            await db.flush()
            from app.services.music_artwork import _jpeg_thumbnail
            cover = _jpeg_thumbnail(files["assets/xass-app-icon-512.png"])
            assert cover
            db.add(MusicEnrichment(track_id=1, result={"manual_artwork":{"source":"owner"}}, artwork_data=cover,
                owner_lyrics={"source":"owner", "synced": True, "lines":[
                    {"time": n*5.0, "text": "Тестовая строка " + str(n+1)} for n in range(15)
                ]}))
            db.add(BusinessConnection(connection_id="synthetic",user_id=101,user_chat_id=101,is_enabled=True))
            db.add_all([InboxPreferences(account_id=101,enabled=True),
                BusinessConnection(connection_id="second",user_id=202,user_chat_id=202,is_enabled=True),
                AccessGrant(user_id=202,is_active=True,can_business=True,can_view_deleted=True),
                InboxPreferences(account_id=202,enabled=True,linked_to=101)])
            other=InboxMessage(connection_id="second",account_id=202,chat_id=1010,message_id=1,
                               label="Второй диалог",sent_at=int(datetime.now().timestamp()),deleted=True)
            db.add(other)
            await db.flush()
            db.add_all([InboxVersion(item_id=other.id,account_id=202,event_key="tg:20",kind="create",
                at=other.sent_at,body="Синтетическое сообщение второго аккаунта"),
                InboxVersion(item_id=other.id,account_id=202,event_key="tg:21",kind="delete",at=other.sent_at+3)])
            item=InboxMessage(connection_id="synthetic",account_id=101,chat_id=555,message_id=1,
                              label="Тестовый диалог",sent_at=int(datetime.now().timestamp()))
            db.add(item)
            await db.flush()
            db.add(InboxVersion(item_id=item.id,account_id=101,event_key="tg:2",kind="create",
                                at=item.sent_at,body="Тестовое сообщение"))
            for idx, (chat, title, body, sent, edited, removed) in enumerate((
                (1010, "Михаил Сергеев", "Микс готов! Послушаешь?", False, None, False),
                (1010, "Михаил Сергеев", "После встречи включу в наушниках", True, None, False),
                (1010, "Михаил Сергеев", "Я обновил обложку альбома", False, "Заменил обложку альбома. Посмотри новую версию", True),
                (1010, "Михаил Сергеев", "Супер. Проверю сегодня", True, None, True),
                (1010, "Михаил Сергеев", "Договорились", False, None, False),
                (1111, "Команда проекта", "Какие планы на неделю?", False, None, True),
                (1234, "Саша", "Отправлю макеты вечером", True, "Макеты уже отправил", False),
                (1245, "Анна", None, False, None, True),
            ), 4):
                stamp=item.sent_at+idx*120-1100
                message=InboxMessage(connection_id="synthetic",account_id=101,chat_id=chat,message_id=idx,
                                     label=title,sent_at=stamp,deleted=removed,outgoing=sent)
                db.add(message)
                await db.flush()
                for off, (kind, content) in enumerate([("create",body),("edit",edited),("delete",None)]):
                    if content or (kind=="delete" and removed):
                        db.add(InboxVersion(item_id=message.id,account_id=101,event_key=f"tg:{10*idx+off}",
                                            kind=kind,at=stamp+off,body=content))
            await db.commit()
        try:
            yield
        finally:
            await engine.dispose()
    main.app.router.lifespan_context=life
    public,publication={},None
    if len(sys.argv)==5:
        from app.services.public_projects import PublicProjects,add_catalog_entry
        public=site_public.assets(Path(sys.argv[3]).read_bytes(),
            "eb1db1ba9aa965b21d6a5a41e575db84a7bf8d4b8abae7d8acccb63c8f662409")
        main.settings.projects_json_path=str(root/"data"/"projects.json")
        main.settings.projects_backups_dir=str(root/"data"/"backups")
        with zipfile.ZipFile(sys.argv[4]) as source:
            add_catalog_entry(main.settings,json.loads(source.read("seed/projects.json")))
        publication=PublicProjects(public,main.settings)
        main.app.state.projects_publication=publication
    gateway=original_site.application(main.app,public,files,publication=publication)
    async def testapp(scope, receive, send):
        if scope["type"]=="http" and port==18191:
            user=miniapp.MiniAppUser(101,"Тест","","",True)
            cookie=pwa_auth.COOKIE_NAME+"="+pwa_auth.issue_session(user,main.settings)
            headers=[(k,v) for k,v in scope["headers"] if k!=b"cookie" and not (
                k==b"origin" and v==f"http://127.0.0.1:{port}".encode())]
            scope=dict(scope, headers=headers+[(b"cookie",cookie.encode())])
        await gateway(scope,receive,send)
    uvicorn.run(testapp,host="127.0.0.1",port=port,access_log=False,log_level="error")

if __name__=="__main__":
    bundle=Path(sys.argv[1]).absolute()
    original=Path.cwd()
    with tempfile.TemporaryDirectory(prefix="xass-ui-") as work:
        try:
            run(Path(work),bundle,int(sys.argv[2]))
        finally:
            os.chdir(original)
