"""Read-only public XASS portal. Never mounts the Telegram worker or the source tree."""
from __future__ import annotations

import base64
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sys
import zipfile

APEX = "redvps.site"
HOSTS = {f"{h}{suffix}".encode("ascii") for h in (APEX, "www."+APEX) for suffix in ("",":443")}
ALIAS = {"/": "index.html", "/index.html": "index.html", "/index.php": "index.html",
         "/profile": "index.html", "/profile.php": "index.html", "/projects": "projects/index.html",
         "/projects.php": "projects/index.html", "/projects/": "projects/index.html",
         "/projects/index.html": "projects/index.html"}
IMAGE = re.compile(r"assets/(?:(?:portrait|cover)-[0-9a-f]{20}\.jpg|xass-(?:hero-glass|app-icon-192)\.png)")
MAX_SIZE = 12 * 1024**2
HEADERS = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
    (b"cross-origin-resource-policy", b"same-origin"),
)


def need(test):
    if not test:
        raise ValueError("Invalid public XASS package")


def csp(body):
    scripts = re.findall(rb"<script>(.*?)</script>",body,re.S)
    allow = [b"'sha256-"+base64.b64encode(hashlib.sha256(s).digest())+b"'" for s in scripts]
    return (b"default-src 'none'; script-src "+(b" ".join(allow) or b"'none'")+
            b"; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; img-src 'self' data:;"
            b" font-src 'self' https://fonts.gstatic.com; frame-ancestors 'none'; base-uri 'none';"
            b" form-action 'none'; connect-src 'none'; object-src 'none'")


def assets(blob, checksum):
    need(0 < len(blob) <= MAX_SIZE and hashlib.sha256(blob).hexdigest() == checksum)
    result = {}
    with zipfile.ZipFile(BytesIO(blob)) as z:
        files = z.infolist()
        need(2 <= len(files) <= 64 and sum(f.file_size for f in files) <= MAX_SIZE)
        for item in files:
            name = item.filename
            need(item.orig_filename == name and name not in result and 0 < item.file_size <= MAX_SIZE)
            need(not item.flag_bits & 1 and item.compress_type in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED))
            need(name in ALIAS.values() or IMAGE.fullmatch(name))
            raw = z.read(item)
            need(len(raw) == item.file_size)
            if name.endswith(".html"):
                need(raw.lower().startswith(b"<!doctype html>") and b"<?" not in raw)
                mime = b"text/html; charset=utf-8"
                headers = [(b"content-security-policy",csp(raw)), (b"cache-control",b"no-cache")]
            else:
                mime = b"image/png" if name.endswith(".png") else b"image/jpeg"
                need(raw.startswith(b"\x89PNG\r\n\x1a\n" if mime == b"image/png" else b"\xff\xd8"))
                headers = [(b"cache-control", b"public, max-age=3600")]
            tag = b'"'+hashlib.sha256(raw).hexdigest().encode()+b'"'
            result[name] = (raw,[(b"content-type",mime),(b"etag",tag),*headers],tag)
    need(set(ALIAS.values()) <= result.keys())
    return result


def application(files, *, preview=None):
    hosts = HOSTS if preview is None else {preview.encode("ascii")}

    async def app(scope, receive, send):
        async def respond(code, body=b"", headers=()):
            pairs = [*HEADERS, *headers]
            if code != 304:
                pairs.append((b"content-length", str(len(body)).encode()))
            await send({"type":"http.response.start","status":code,"headers":pairs})
            await send({"type":"http.response.body","body":b"" if method=="HEAD" or code==304 else body})

        method = scope["method"]
        host = [v.lower() for k,v in scope["headers"] if k.lower()==b"host"]
        if len(host)!=1 or host[0] not in hosts:
            return await respond(421)
        if method not in ("GET","HEAD"):
            return await respond(405, headers=[(b"allow",b"GET, HEAD")])
        path = scope["path"]
        if path == "/health":
            return await respond(200,b'{"status":"ok","service":"xass-public","api":false}',
                                 [(b"content-type",b"application/json"),(b"cache-control",b"no-store")])
        key = ALIAS.get(path)
        if not key and path.startswith("/assets/"):
            key = path[1:]
        if key not in files:
            if path in ("/miniapp.php","/proxy.php") or path.startswith(("/agent/", "/api/")):
                return await respond(503,b'{"ok":false,"detail":"XASS API not connected"}',
                                     [(b"content-type", b"application/json"),(b"cache-control",b"no-store")])
            return await respond(404)
        body, headers, tag = files[key]
        if (b"if-none-match",tag) in scope["headers"]:
            return await respond(304,headers=headers)
        return await respond(200,body,headers)

    return app


def run(files, *, preview=None):
    import uvicorn
    print(json.dumps({"service":"xass-public","files":len(files),"backend":False}), flush=True)
    uvicorn.run(application(files,preview=preview),host="127.0.0.1" if preview else "0.0.0.0",
                port=18087 if preview else 8080, lifespan="off", loop="asyncio", http="h11",
                ws="none", proxy_headers=False, access_log=False, server_header=False,
                log_config=None, log_level="critical", timeout_keep_alive=4, limit_concurrency=24)


def launch():
    folder = Path("/web")
    need(sys.platform == "linux" and os.geteuid() > 0)
    need(all(os.statvfs(p).f_flag & os.ST_RDONLY for p in ("/",folder)))
    need(not any(k in os.environ for k in ("BOT_TOKEN","DISCORD_BOT_TOKEN","XASS_SEALED_SHA256")))
    need(not any(Path(p).exists() for p in ("/run/xass","/run/vpn","/srv/recovery","/srv/live","/var/run/docker.sock")))
    path = folder / "XASS-public-20261215.zip"
    need(not path.is_symlink() and path.is_file() and path.stat().st_nlink==1 and path.stat().st_size <= MAX_SIZE)
    run(assets(path.read_bytes(),os.environ["XASS_PUBLIC_SHA256"]))


if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="preview":
        run(assets(Path(sys.argv[2]).read_bytes(),sys.argv[3]),preview="127.0.0.1:18087")
    elif len(sys.argv)==1:
        launch()
    else:
        raise SystemExit(2)
