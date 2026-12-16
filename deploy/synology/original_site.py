"""NAS entry point for the original Mini App. No PHP execution, bot token or poller."""
from __future__ import annotations

import base64
import hashlib
import json
import re
from urllib.parse import parse_qsl, unquote, unquote_to_bytes

from deploy.synology import site_public

ASSET = re.compile(r"assets/(?:miniapp-[a-z-]+\.(?:css|js)|xass-app-icon-\d+\.png|music-note\.svg|xass-e2e\.js)")
FIXED = {"miniapp.php":"text/html; charset=utf-8", "offline.html":"text/html; charset=utf-8",
         "manifest.webmanifest":"application/manifest+json",
         "sw.js":"application/javascript; charset=utf-8"}
TYPES = {"js":"application/javascript; charset=utf-8", "css":"text/css; charset=utf-8",
         "png":"image/png", "svg":"image/svg+xml"}
LIMIT = 48*1024*1024

def mini_assets(files):
    bundle = {}
    for name, body in files.items():
        if name not in FIXED and not ASSET.fullmatch(name):
            raise ValueError("unexpected Mini App file")
        headers = [(b"content-type", (FIXED.get(name) or TYPES[name.rsplit(".",1)[-1]]).encode()),
                   (b"cache-control", b"private, no-store"), (b"x-content-type-options", b"nosniff"),
                   (b"referrer-policy", b"no-referrer")]
        if name == "miniapp.php":
            if b"<?" in body or not body.startswith(b"<!doctype html>"):
                raise ValueError("unexpected Mini App markup")
            scripts = re.findall(br"<script>(.*?)</script>",body,re.S)
            hashes = [b"'sha256-"+base64.b64encode(hashlib.sha256(s.replace(b"\r\n",b"\n")).digest())+b"'" for s in scripts]
            policy = (b"default-src 'self'; script-src 'self' https://telegram.org/js/ " + b" ".join(hashes) +
                      b"; style-src 'self' 'unsafe-inline'; connect-src 'self'; object-src 'none'; "
                      b"img-src 'self' data: blob: https:; media-src 'self' blob:; base-uri 'none'; "
                      b"frame-src https://oauth.telegram.org; frame-ancestors 'self' https://web.telegram.org "
                      b"https://webk.telegram.org https://webz.telegram.org; form-action 'self'")
            headers.append((b"content-security-policy", policy))
        bundle["/"+name] = (body, headers)
    return bundle


def path_for(scope):
    path = scope["path"]
    query = scope["query_string"]
    original = scope.get("raw_path") or path.encode()
    envelope = False
    if len(query)>16384 or len(original)>4096:
        raise ValueError
    if path == "/proxy.php":
        pairs = parse_qsl(query.decode("ascii"),keep_blank_values=True,errors="strict",max_num_fields=12)
        args = dict(pairs)
        if len(pairs)!=len(args):
            raise ValueError
        path, _, inner = args.get("_p","").partition("?")
        if not path.startswith("/"):
            path = "/" + path
        original, query = path.encode("ascii"), inner.encode("ascii")
        path = unquote(path,errors="strict")
        envelope = args.get("_binary")!="1" and args.get("_passthrough")!="1"
    if (re.search(r"[\\?#%\x00-\x1f\x7f]", path) or "//" in path
            or {".",".."} & set(path.split("/")) or b"#" in query
            or re.search(br"[\x00-\x1f\x7f]",unquote_to_bytes(query))):
        raise ValueError
    return path,original,query,envelope


def allowed(path):
    if path == "/health":
        return True
    if path.startswith("/api/mini/"):
        return not any(path.startswith("/api/mini/"+x) for x in
                       ("restart","run-update","config/restore","diagnostics/action","hermes/",
                        "server-backups","agents/installer"))
    if path.startswith(("/api/pwa/","/api/native/","/agent/")):
        return not path.startswith(("/agent/archive/","/agent/migration/","/agent/update","/agent/installer/"))
    return bool(re.fullmatch(r"/api/music/tracks/[1-9][0-9]*/stream", path))


async def reply(send, code, body, headers=(), *, head=False):
    pairs = [*headers,(b"content-length",str(len(body)).encode())]
    await send(dict(type="http.response.start",status=code,headers=pairs))
    await send(dict(type="http.response.body",body=b"" if head else body))


async def api_call(app, scope, receive, send, envelope):
    # Only buffer JSON for clients expecting the historical PHP envelope.
    # Streaming audio, Range/HEAD, PWA cookies and binary downloads pass through.
    parts = bytearray()
    headers = []
    code = 500
    async def output(event):
        nonlocal code, headers, envelope
        if event["type"]=="http.response.start":
            code = event["status"]
            headers = [(k,v) for k,v in event["headers"] if k.lower() not in
                       {b"cache-control", b"x-content-type-options", b"referrer-policy"}]
            headers.extend([(b"cache-control",b"private, no-store"),(b"x-content-type-options", b"nosniff"),
                            (b"referrer-policy",b"no-referrer")])
            envelope = envelope and code != 204 and any(
                k==b"content-type" and b"application/json" in v for k,v in headers)
            if not envelope:
                await send(dict(event,headers=headers))
            return
        if not envelope:
            return await send(event)
        parts.extend(event.get("body", b""))
        if len(parts)>LIMIT:
            raise ValueError("JSON too large")
        if not event.get("more_body"):
            data = json.dumps({"_s":code,"_b":parts.decode("utf8")},ensure_ascii=False).encode()
            await reply(send,200,data,[(k,v) for k,v in headers if k!=b"content-length"])
    await app(scope,receive,output)

def application(original, public, files, *, publication=None):
    website = site_public.application(public)
    assets = mini_assets(files)
    async def gateway(scope,receive,send):
        if scope["type"]=="lifespan":
            return await original(scope,receive,send)
        head = scope["method"]=="HEAD"
        async def error(code, reason):
            return await reply(send,code,json.dumps({"ok":False,"detail":reason},ensure_ascii=False).encode(),
                [(b"content-type",b"application/json"),(b"cache-control",b"no-store")],head=head)

        hosts = [v.lower() for k,v in scope["headers"] if k==b"host"]
        if len(hosts)!=1 or hosts[0] not in site_public.HOSTS:
            return await error(421,"Некорректный адрес")
        # No proxy-supplied identity, cookie or forwarding defaults.
        try:
            path, raw, query, envelope = path_for(scope)
        except (ValueError,TypeError):
            return await error(400,"Некорректный путь")
        if scope["path"]!="/proxy.php":
            if path in assets:
                if scope["method"] not in {"GET","HEAD"}:
                    return await error(405,"Требуется GET")
                return await reply(send,200,*assets[path],head=head)
            if publication and (path in site_public.ALIAS or path.startswith("/assets/") and
                                path[1:] in publication.files):
                return await site_public.application(publication.files)(scope,receive,send)
            if path in site_public.ALIAS or path.startswith("/assets/") and path[1:] in public:
                return await website(scope,receive,send)
            if path=="/health":
                return await reply(send,200,b'{"status":"ok","service":"xass","api":true}',
                    [(b"content-type",b"application/json"),(b"cache-control",b"no-store")],head=head)
        if not allowed(path):
            return await error(404,"Операция недоступна на этом сервере")
        names = {b"host",b"x-telegram-init-data",b"x-xass-action-proof",b"x-xass-cipher",
                 b"x-xass-inner-type",b"x-api-key",b"authorization", b"cookie",b"content-type",
                 b"content-length",b"range",b"if-range",b"origin",b"user-agent",b"accept"}
        headers = [(k,v) for k,v in scope["headers"] if k in names]
        if len({k for k,_ in headers})!=len(headers):
            return await error(400,"Повтор заголовка")
        source = dict(headers)
        if b"origin" in source and source[b"origin"] != b"https://"+hosts[0].removesuffix(b":443"):
            return await error(403,"Неверный источник запроса")
        if scope["method"] not in {"GET","HEAD"}:
            size = source.get(b"content-length",b"")
            if not size.isdigit() or len(size)>9 or int(size)>LIMIT:
                return await error(413,"Загрузите файл частями")
        headers.extend([(b"x-forwarded-proto",b"https"),(b"x-forwarded-host",hosts[0])])
        new_scope = dict(scope,scheme="https",path=path,raw_path=raw,query_string=query,headers=headers)
        return await api_call(original,new_scope,receive,send,envelope and not head)
    return gateway
