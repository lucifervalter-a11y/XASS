"""Build the public redvps snapshot from pinned, staged XASS files, not from a live database."""
from __future__ import annotations

import argparse
import hashlib
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import urlsplit
import zipfile


ROOT = Path(__file__).resolve().parents[2]
FILES = ("profile", "projects", "site_config", "quotes")
STATIC = ("xass-app-icon-192.png", "xass-hero-glass.png")
KEYS = ("name", "title", "bio", "username", "telegram_url", "avatar_url", "stack", "quote")
LIMIT = 8 * 1024 * 1024


def need(test, reason):
    if not test:
        raise ValueError(reason)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path, size=LIMIT):
    for item in (path, *path.parents):
        need(not item.is_symlink() and not getattr(item, "is_junction", lambda: False)(), "link in input")
    need(path.is_file() and 0 < path.stat().st_size <= size, "missing or oversized input")
    return path.read_bytes()


def safe_url(url):
    if not url:
        return ""
    need(isinstance(url, str) and len(url) <= 1024, "bad link")
    parts = urlsplit(url)
    need(parts.scheme == "https" and parts.hostname and not parts.username and not parts.password
         and not parts.query and not parts.fragment and parts.port in (None, 443)
         and not re.search(r'[\s\\<>"\x00-\x1f]', url), "check external URL before publication")
    return url


def photo(raw):
    # Drop JPEG metadata without altering the encoded picture.
    need(raw.startswith(b"\xff\xd8") and raw.endswith(b"\xff\xd9"), "expected JPEG")
    pos = 2
    result = bytearray(raw[:2])
    while pos < len(raw):
        need(pos + 4 <= len(raw) and raw[pos] == 255, "bad JPEG")
        marker = raw[pos + 1]
        if marker == 0xda:
            need(not any(x in raw[pos:] for x in (b"Exif\x00", b"xmpmeta", b"Photoshop 3.0")), "review metadata")
            return bytes(result) + raw[pos:]
        size = int.from_bytes(raw[pos+2:pos+4], "big")
        end = pos+2+size
        need(size >= 2 and end <= len(raw), "bad JPEG segment")
        if not (0xe1 <= marker <= 0xed or marker in (0xef, 0xfe)):
            result += raw[pos:end]
        pos = end
    raise ValueError("missing JPEG scan")


def site_data(stage, index_sha):
    index = read(stage/"data/recovery-index.json", 32*1024*1024)
    need(digest(index) == index_sha, "recovery index mismatch")
    entries = json.loads(index)

    def checked(name):
        raw = read(stage / name)
        need(entries.get("payload/" + name) == [len(raw), digest(raw)], "source does not match recovery index")
        return raw

    assets = {}

    def image(src, folder):
        if not src:
            return ""
        need(isinstance(src, str) and re.fullmatch(
            r"/?" + re.escape(folder) + r"/[A-Za-z0-9_-]{1,140}\.(?:jpe?g|png|webp)", src, re.I), "invalid image path")
        raw = photo(checked(src.removeprefix("/")))
        name = "assets/portrait-" + digest(raw)[:20] + ".jpg" if folder == "data/avatars" else (
            "assets/cover-" + digest(raw)[:20] + ".jpg")
        assets[name] = raw
        return "/" + name

    def illustration(obj, folder):
        if not obj:
            return {"type": "image", "src": ""}
        need(isinstance(obj, dict) and (not obj.get("src") or obj.get("type") == "image"), "review non-image cover")
        return {"type": "image", "src": image(obj.get("src"), folder)}

    p, jobs, cfg, sayings = (json.loads(checked("data/" + name + ".json")) for name in FILES)
    p_out = {k: p[k] for k in KEYS if k in p}
    p_out["telegram_url"] = safe_url(p.get("telegram_url"))
    p_out["avatar_url"] = image(p.get("avatar_url"), "data/avatars")
    p_out["links"] = [{"label": item["label"], "url": safe_url(item["url"])} for item in p.get("links", [])]
    if isinstance(jobs, dict):
        jobs = jobs["projects"]
    job_out = []
    for job in jobs:
        public = {k: job[k] for k in (
            "id", "title", "subtitle", "description", "status", "years", "tags", "featured", "sort"
        ) if k in job}
        public["cover"] = illustration(job.get("cover"), "assets/projects")
        public["url"] = safe_url(job.get("url"))
        job_out.append(public)
    if isinstance(sayings, dict):
        sayings = sayings["quotes"]
    quote_out = [q.get("text") if isinstance(q, dict) else q for q in sayings]
    need(all(isinstance(q, str) and q.strip() for q in quote_out), "bad quote")
    # Do not advertise August's telemetry or invoke an unconnected live player.
    widgets = [w for w in ("about", "quotes", "projects", "contacts") if w in cfg.get(
        "widgets", ("about", "quotes", "projects", "contacts"))]
    need(p_out.get("name") and job_out and widgets, "empty restored site")
    cfg_out = {"projects_background": illustration(cfg.get("projects_background"), "assets/backgrounds"),
               "widgets": widgets, "accent_color": cfg.get("accent_color", "#376dff")}
    return dict(zip(FILES, (p_out, job_out, cfg_out, quote_out), strict=True)), assets


class CheckPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.files = set()
        self.urls = []
        self.ids = set()

    def handle_starttag(self, tag, attrs):
        row = dict(attrs)
        if row.get("id"):
            self.ids.add(row["id"])
        for attr in ("src", "href", "poster"):
            if not row.get(attr):
                continue
            url = row[attr]
            if url.startswith("#"):
                continue
            if tag == "a" and url.startswith("https://"):
                safe_url(url)
                self.urls.append(url)
                continue
            if tag == "link" and urlsplit(url).hostname in ("fonts.gstatic.com", "fonts.googleapis.com"):
                continue
            need(url.startswith("/") and not url.startswith("//") and not urlsplit(url).netloc, "unverified resource")
            self.files.add(urlsplit(url).path.removeprefix("/"))


def render(php, content):
    with tempfile.TemporaryDirectory(prefix="xass-public-render-") as tmp:
        folder = Path(tmp)
        env = {k:v for k,v in os.environ.items() if k.upper() in ("SYSTEMROOT","WINDIR","TEMP","TMP","LANG")}
        for name, value in content.items():
            dest = folder / (name+".json")
            dest.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
            env[name.upper()+"_JSON_PATH"] = str(dest)
        pages = {}
        for src, dst in (("profile.php", "index.html"), ("projects.php", "projects/index.html")):
            run = subprocess.run([str(php), "-n", "-d", "display_errors=stderr", "-d", "error_reporting=-1",
                                  "-f", str(ROOT/src)], cwd=folder, env=env, stdin=subprocess.DEVNULL,
                                 capture_output=True, timeout=16)
            need(run.returncode == 0 and not run.stderr, "PHP template failed: "+src)
            page = run.stdout.decode("utf-8").replace("\r\n","\n")
            need("<!doctype html>" in page.lower() and "<?" not in page, "incomplete page")
            page = page.replace('href="/profile.php"', 'href="/"')
            if dst == "index.html":
                need('id="xassPublicMusic"' not in page, "live data in snapshot")
                page = re.sub(r'<(?:link|script) [^>]*(?:href|src)="/assets/profile-music\.(?:css|js)[^>]*>(?:</script>)?', '', page)
                anchor = '<div class="project-list reveal" data-delay="1">'
                need(page.count(anchor) == 1, "projects section unavailable")
                page = page.replace(anchor, '<a class="button" href="/projects/">Все проекты</a>\n'+anchor)
                # This snapshot never makes external requests for a user's old track.
                page = re.sub(r"    const art = document.getElementById\('albumArt'\);.*?(?=\n    if \(!reduced && matchMedia)", "", page, flags=re.S)
            need(not re.search(r'(?:vk_access_token|iphone_hook_key|weather_latitude|weather_longitude|\.env\b|BEGIN PRIVATE KEY|[0-9]{6,20}:[A-Za-z0-9_-]{30,})', page, re.I), "secret-like data in output")
            pages[dst] = page.encode()
    return pages


def package(stage, index_sha, php, out):
    need(not out.exists(), "choose a new output file")
    data, entries = site_data(stage, index_sha)
    pages = render(php, data)
    entries.update(pages)
    for name in STATIC:
        entries["assets/"+name] = read(ROOT/"assets"/name)
    for path, contents in pages.items():
        check = CheckPage()
        check.feed(contents.decode("utf-8"))
        check.close()
        need(not (check.files - set(entries) - {"","projects/"}), "missing asset or unapproved reference")
        if path == "index.html":
            need({"projects", "about", "quotes", "contacts"} <= check.ids, "incomplete profile")
            need(html.escape(data["profile"]["name"], quote=False).encode() in contents, "profile mismatch")
        need(all(html.escape(job["title"], quote=False).encode() in contents for job in data["projects"]),
             "some project titles missing")
    with zipfile.ZipFile(out, "x", compression=zipfile.ZIP_DEFLATED) as z:
        for path, content in sorted(entries.items()):
            z.writestr(zipfile.ZipInfo(path, date_time=(2026,1,1,0,0,0)),content,compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(out) as z:
        need(all(z.read(name) == raw for name,raw in entries.items()),"archive verification")
    return {"files":len(entries), "projects":len(data["projects"]), "quotes":len(data["quotes"]),
            "images":len(entries)-len(pages), "bytes":out.stat().st_size,"sha256":digest(read(out, 32*1024*1024))}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--stage", type=Path, required=True)
    cli.add_argument("--index-sha", required=True)
    cli.add_argument("--php", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    print(json.dumps(package(args.stage, args.index_sha, args.php, args.out)))
