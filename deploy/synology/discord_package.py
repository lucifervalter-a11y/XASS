"""Create three alternative, non-starting DSM manifests from a trusted local XASS layout."""
from copy import deepcopy
from pathlib import Path
import argparse
import hashlib
import json
import re
import sys
import zipfile

ROOT=Path(__file__).absolute().parents[2]
sys.path.insert(0,str(ROOT))
from deploy.synology import original_package,site_snapshot

SOURCES = ("app/services/mihomo_profile.py","app/services/integration_route.py",
           "app/services/agent_updates.py","app/services/server_migration.py",
           "deploy/discord_voice_bot.py","deploy/discord_voice_relay.py",
           "deploy/synology/discord_catalog.py","deploy/synology/discord_runtime.py",
           "deploy/synology/mihomo_worker.py","deploy/synology/acceptance.py","deploy/synology/bots.py")
START = original_package.START.partition("try:\n    from deploy.synology.original_runtime")[0].replace(
    "/original/XASS-original.zip", "/original/XASS-discord.zip") + """try:
    from deploy.synology import discord_runtime,bots
    discord_runtime.launch(sys.argv[1])
except Exception as exc:
    code=str(exc) if isinstance(exc,bots.Stop) else type(exc).__name__
    print('XASS Discord:',code if code.replace('_','').isalnum() and len(code)<80 else 'not_ready',flush=True)
    raise SystemExit(1) from None"""


def package(output):
    with zipfile.ZipFile(output,"x") as archive:
        for directory in ("app", "app/services", "deploy", "deploy/synology"):
            archive.writestr(zipfile.ZipInfo(directory+"/__init__.py"),b"")
        for name in SOURCES:
            body=site_snapshot.read(ROOT/name).replace(b"\r\n",b"\n")
            compile(body,name,"exec")
            if re.search(rb"-----BEGIN [A-Z ]*PRIVATE KEY|[0-9]{6,20}:[A-Za-z0-9_-]{32,}",body):
                raise ValueError("review source")
            archive.writestr(zipfile.ZipInfo(name),body,compress_type=zipfile.ZIP_DEFLATED)
    return hashlib.sha256(output.read_bytes()).hexdigest()


def manifest(original, digest, folder, mode):
    if mode not in {"check","register-music","serve"} or not re.fullmatch("xass-discord-[a-z0-9-]+",folder):
        raise ValueError("check package name or mode")
    source=original["services"]
    parent=next(x["source"] for x in source["telegram"]["volumes"] if x["target"]=="/srv/live")
    if not parent.startswith("/volume1/") or not parent.endswith("/xass-live") or ".." in parent:
        raise ValueError("check installation path")
    base=parent.rsplit("/",1)[0]
    def mount(path,target,readonly=True):
        return {"type":"bind","source":base+"/"+path,"target":target,
                "read_only":readonly,"bind":{"create_host_path":False}}
    common=mount(folder,"/original")
    def worker(command):
        template=source["vpn"]
        if not template["read_only"] or template.get("cap_drop")!=["ALL"] or template.get("pull_policy")!="never":
            raise ValueError("check runtime policy")
        fields=("image","user","pull_policy","read_only","cap_drop","security_opt","pids_limit","mem_limit","tmpfs")
        val={k:deepcopy(template[k]) for k in fields}
        val.update(command=[command],entrypoint=["/usr/local/bin/python","-I","-B","-u","-c",START],
                   environment={"XASS_PACK_INDEX":template["environment"]["XASS_PACK_INDEX"],"XASS_CODE":digest},
                   restart="unless-stopped" if mode=="serve" else "no")
        return val
    vpn=worker("vpn-serve")
    proxy=source["vpn"]
    key=next(x for x in proxy["volumes"] if x["target"]=="/run/vpn")
    if not key.get("read_only") or not key["source"].startswith(base+"/xass-vpn-"):
        raise ValueError("check existing isolated profile path")
    vpn["environment"].update(XASS_MIHOMO_SCOPE="discord-voice",
                              XASS_VPN_PROFILE_SHA256=proxy["environment"]["XASS_VPN_PROFILE_SHA256"])
    vpn.update(network_mode="bridge",volumes=[common,deepcopy(key)],healthcheck=deepcopy(proxy["healthcheck"]))
    catalog=worker("catalog")
    catalog.update(network_mode="none",volumes=[common,mount("xass-live/telegram","/source"),
        mount("xass-discord-index","/catalog",False)],healthcheck={
        "test":["CMD","/usr/local/bin/python","-I","-B","-c","import os,time;raise SystemExit(not 0<=time.time()-os.stat('/catalog/music.db').st_mtime<65)"],
        "interval":"15s","timeout":"7s","retries":4,"start_period":"15s"})
    discord=worker(mode)
    discord.update(network_mode="service:vpn",volumes=[common,mount("xass-discord-index","/catalog"),
        mount("xass-live/telegram/data/music-library","/music"),mount("xass-discord-credentials","/run/xass")],
        depends_on={n:{"condition":"service_healthy"} for n in ("vpn","catalog")},stop_grace_period="30s")
    discord["environment"].update(XASS_DISCORD_PROXY="mihomo://127.0.0.1:17890",XASS_DISCORD_VOICE="mihomo-loopback")
    return {"services":{"vpn":vpn,"catalog":catalog,"discord":discord}}


def build(release, output):
    original=json.loads((release/"XASS-23-Original-Telegram-DSM.yaml").read_bytes())
    output.mkdir(exist_ok=False)
    digest=package(output/"XASS-discord.zip")
    for mode in ("check","register-music","serve"):
        result=manifest(original,digest,output.name,mode)
        with (output/("Discord-"+mode+".yaml")).open("x",encoding="utf-8",newline="\n") as f:
            json.dump(result,f,indent=2)
    print("XASS-discord.zip SHA256",digest)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("release",type=Path)
    parser.add_argument("destination",type=Path)
    args=parser.parse_args()
    build(args.release,args.destination)
