"""Build the tokenless web and single-poller XASS release for the installed NAS runtime."""
from copy import deepcopy
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import zipfile

ROOT = Path(__file__).absolute().parents[2]
sys.path.insert(0,str(ROOT))
from deploy.synology import site_snapshot, original_site

START = """import os,sys,hashlib
from pathlib import Path
sys.path.insert(0,'/opt/xass')
import nas
nas.setup()
p=Path('/original/XASS-original.zip')
if p.is_symlink() or not p.is_file() or p.stat().st_nlink!=1 or p.stat().st_size>10000000 or hashlib.sha256(p.read_bytes()).hexdigest()!=os.environ['XASS_CODE']:
    raise SystemExit('package_check_failed')
sys.path.insert(0,str(p))
try:
    from deploy.synology.original_runtime import launch
    launch(sys.argv[1])
except Exception as exc:
    tb=exc.__traceback__
    location=0
    while tb is not None:
        if tb.tb_frame.f_code.co_filename.endswith('/deploy/synology/original_runtime.py') and tb.tb_frame.f_code.co_name!='check':
            location=tb.tb_lineno
        tb=tb.tb_next
    print('XASS startup error',type(exc).__name__,'runtime_line',location,flush=True)
    raise SystemExit(1) from None"""
HEALTH = """import http.client,json
c=http.client.HTTPConnection('127.0.0.1',8080,timeout=4)
for path,status in (('/health',200),('/miniapp.php',200),('/api/mini/bootstrap',401)):
    c.request('GET',path,headers={'Host':'redvps.site'})
    r=c.getresponse()
    content=r.read()
    if r.status!=status or (path=='/health' and not json.loads(content)['api']) or (path.endswith('php') and b'view-music' not in content): raise SystemExit(1)"""


def package(stage,index,output):
    seed,_=site_snapshot.site_data(stage,index)
    pkg = {}
    for path in (ROOT/"app").rglob("*.py"):
        name=path.relative_to(ROOT).as_posix()
        if not re.fullmatch(r"app/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+\.py",name):
            raise ValueError("review app sources")
        pkg[name]=b"" if path.name=="__init__.py" and not path.stat().st_size else site_snapshot.read(path)
    pkg["deploy/__init__.py"]=pkg["deploy/synology/__init__.py"]=b""
    for module in ("bots","credentials","live","status","acceptance","site_public","original_site","original_runtime","worker_backup"):
        name=f"deploy/synology/{module}.py"
        pkg[name]=site_snapshot.read(ROOT/name)
    front = {name:site_snapshot.read(ROOT/name) for name in original_site.FIXED}
    for name in ("xass_monitor.py", "README.md", "xass-monitor.service"):
        pkg["app/monitor/"+name]=site_snapshot.read(ROOT/"status_agents"/"server"/name)
    html=front["miniapp.php"].replace(b"\r\n",b"\n")
    if not html.startswith(b"<?php declare(strict_types=1); ?>\n") or html.count(b"<?")!=1:
        raise ValueError("review PHP changes")
    html=html.split(b"\n",1)[1]
    html=html.replace(b'<script src="https://telegram.org/js/telegram-web-app.js"></script>',
                      b'<script async src="https://telegram.org/js/telegram-web-app.js"></script>')
    html=html.replace(b"demo=new URLSearchParams(location.search).get('demo')==='1'",b"demo=false")
    if b"demo=false" not in html:
        raise ValueError("no live mode")
    front["miniapp.php"]=html
    for p in (ROOT/"assets").iterdir():
        name="assets/"+p.name
        if original_site.ASSET.fullmatch(name):
            front[name]=site_snapshot.read(p)
    for n in re.findall(br'"/(assets/[a-zA-Z0-9._-]+)',html):
        if n.decode() not in front:
            raise ValueError(n)
    original_site.mini_assets(front)
    for n,body in front.items():
        pkg["front/"+n]=body
    for n,body in seed.items():
        pkg["seed/"+n+".json"]=json.dumps(body,ensure_ascii=False).encode()
    with zipfile.ZipFile(output,"x") as archive:
        for name,value in sorted(pkg.items()):
            if name.endswith(".py"):
                value=value.replace(b"\r\n",b"\n")
                compile(value,name,"exec")
            if re.search(rb"[0-9]{6,20}:[A-Za-z0-9_-]{32,}|-----BEGIN [A-Z ]*PRIVATE KEY-----",value):
                raise ValueError("review file "+name)
            archive.writestr(zipfile.ZipInfo(name),value,compress_type=zipfile.ZIP_DEFLATED)
    return hashlib.sha256(output.read_bytes()).hexdigest()


def build(base, destination, bot_id, *, catalog_waevue=False):
    destination.mkdir(exist_ok=True,parents=True)
    source=base/"xass-nas-build"
    old=json.loads((source/"XASS-17-VPN-Live-DSM.yaml").read_bytes())
    worker=old["services"]["telegram"]
    web=json.loads((base/"redvps-web/XASS-18-Public-DSM.yaml").read_bytes())["services"]["portal"]
    work=next(m for m in worker["volumes"] if m["target"]=="/srv/live")
    parent=work["source"].rsplit("/",1)[0]
    code=package(base/"staged",worker["environment"]["XASS_BASE_INDEX"],destination/"XASS-original.zip")
    port=18089
    bundle=dict(type="bind",source=parent+"/"+destination.name,target="/original",
                read_only=True,bind={"create_host_path":False})
    check=deepcopy(web["healthcheck"])
    check["test"][-1]=HEALTH
    check["start_period"]="55s"
    web.update(ports=[f"127.0.0.1:{port}:8080/tcp"],healthcheck=check,
               tmpfs=["/tmp:rw,noexec,nosuid,nodev,size=256m,mode=1777"],mem_limit="768m")
    del web["environment"]["PORTAL_SHA256"]
    web["environment"]["XASS_BOT_ID"]=str(bot_id)
    web["environment"]["TELEGRAM_BOT_USERNAME"]="redusadminbot"
    if catalog_waevue:
        web["environment"]["XASS_CATALOG_WAEVUE"]="1"
    for k,v in worker["environment"].items():
        if k.startswith("XASS_BASE_"):
            web["environment"][k]=v
    web["volumes"].append(deepcopy(work))
    for mode,s in [("web",web),("telegram",worker)]:
        s["entrypoint"]=["/usr/local/bin/python","-I","-B","-u","-c",START]
        s["command"]=[mode]
        s["environment"]["XASS_CODE"]=code
        s["volumes"].append(bundle)
    worker["environment"]["XASS_ORIGINAL_PANEL"]="1"
    verify=deepcopy(web)
    verify.pop("healthcheck")
    verify.pop("ports")
    verify.update(network_mode="none", restart="no",command=["verify"],
        tmpfs=["/tmp:rw,noexec,nosuid,nodev,size=420m,mode=1777"])
    for m in verify["volumes"]:
        m["read_only"]=True
    backup=json.loads((source/"XASS-16-VPN-Backup-DSM.yaml").read_bytes())
    for s in backup["services"].values():
        if s.get("network_mode") != "none" or not s.get("read_only") or s["volumes"][-1]["target"] != "/srv/backup":
            raise ValueError("review backup isolation")
        s["volumes"][-1]["source"]=parent+"/backup-before-"+destination.name
        s["volumes"].append(bundle)
        s["entrypoint"]=["/usr/local/bin/python","-I","-B","-u","-c",START]
        s["command"]=["backup"]
        s.setdefault("environment", {})["XASS_CODE"]=code
    for filename,val in (("20-Verify",{"services":{"verify":verify}}),
                         ("21-Backup",backup),("22-Original-Web",{"services":{"web":web}}),
                         ("23-Original-Telegram",old)):
        with (destination/("XASS-"+filename+"-DSM.yaml")).open("x",encoding="utf-8",newline="\n") as f:
            json.dump(val,f,indent=2)
    print("XASS-original.zip SHA256",code)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("base",type=Path)
    parser.add_argument("destination",type=Path)
    parser.add_argument("bot_id",type=int)
    parser.add_argument("--catalog-waevue",action="store_true")
    args=parser.parse_args()
    build(args.base,args.destination,args.bot_id,catalog_waevue=args.catalog_waevue)
