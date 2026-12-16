"""Separate XASS project. No Telegram token, Web cookies or interactions endpoint."""
from pathlib import Path
import asyncio
import json
import logging
import os
import sys


def launch(mode):
    import resource
    from deploy.synology import bots, discord_catalog as catalog
    from app.services.integration_route import Route
    need = bots.need
    resource.setrlimit(resource.RLIMIT_CORE, (0,0))
    os.umask(0o077)
    need(os.geteuid()>0 and os.statvfs("/").f_flag & os.ST_RDONLY,"read_only_nonroot_required")
    need(not any(k in os.environ for k in ("BOT_TOKEN","DISCORD_BOT_TOKEN","DISCORD_TOKEN","XASS_SEALED_SHA256"))
         and not Path("/var/run/docker.sock").exists(),"invalid_environment")
    if mode=="vpn-serve":
        from deploy.synology import mihomo_worker
        need(os.environ.get("XASS_MIHOMO_SCOPE")=="discord-voice","unexpected_vpn_scope")
        mihomo_worker.main(mode)
        return
    if mode=="catalog":
        catalog.run()
        return
    need(mode in {"check","register-music","serve"},"unsupported_action")
    need(not any(Path(p).exists() for p in ("/source","/srv/live","/run/vpn","/.env")),"unexpected_mount")
    need(all(os.statvfs(path).f_flag & os.ST_RDONLY for path in ("/run/xass","/music","/catalog")),
         "read_only_mounts_required")
    need(Route.load("discord").supports_voice_udp(),"missing_relay")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    env=bots.safe_bot_environment(Path("/catalog"), "discord", bots.CONFIG)
    db=Path("/catalog")/catalog.NAME
    env.update(DATABASE_URL="sqlite:///"+db.as_posix(), MUSIC_ROOT="/music", XASS_DISCORD_CATALOG="projection")
    need(catalog.fresh(db),"catalog_not_ready")
    from deploy.discord_voice_relay import client_class, associate
    client_class()
    async def preflight():
        reader, writer = await asyncio.wait_for(associate(), 6)
        writer.close()
        await writer.wait_closed()
        return await bots.preflight("discord",env)
    status=asyncio.run(preflight())
    print(json.dumps({"phase":"discord_check","relay":"local","catalog":"fresh",**status}),flush=True)
    if mode=="check":
        return
    need(status["music"] in ({"absent","ready"} if mode=="register-music" else {"ready"}),
         "check_music_registration")
    os.environ.update(env)
    from deploy import discord_voice_bot
    sys.argv=["discord"] + (["--register-music"] if mode=="register-music" else [])
    discord_voice_bot.main()
