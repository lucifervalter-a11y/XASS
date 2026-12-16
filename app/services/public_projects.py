"""Explicit project publication for Synology. No arbitrary path mounts or server-side URL fetches."""
from __future__ import annotations

from hashlib import sha256
from html import escape
from io import BytesIO
import json
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit
import warnings

from PIL import Image, ImageOps

from app.services.projects_store import normalize_projects, project_url, _atomic_write_json, backup_json_file
from app.services.server_migration import _no_symlinks

STATUS = dict(working="Рабочий", testing="Тестирование", stable="Стабильно", unstable="Нестабильно",
              archived="Архив", dev="Разработка")
BUILTIN = re.compile(r"/assets/cover-[0-9a-f]{20}\.jpg")
UPLOADED = re.compile(r"/assets/projects/[a-zA-Z0-9_-]{1,160}\.(?:jpe?g|png|webp)")
PUBLIC_IMAGE = re.compile(r"/assets/project-[a-f0-9]{64}\.jpg")
MAX_FILE = 10 * 1024**2
MAX_IMAGES = 32 * 1024**2
PUBLISHED = "projects-public.json"


def cleaned_cover(raw: bytes) -> bytes:
    if not 0 < len(raw) <= MAX_FILE:
        raise ValueError("Размер обложки должен быть до 10 МБ.")
    # No animated WebP or plugin autodetection. Verify the canvas before opening.
    if raw[:4] == b"RIFF":
        if raw[8:12] != b"WEBP" or len(raw) < 30:
            raise ValueError("Некорректная обложка WebP.")
        if raw[12:16] == b"VP8X":
            w = int.from_bytes(raw[24:27], "little") + 1
            h = int.from_bytes(raw[27:30], "little") + 1
            if raw[20] & 2 or w*h > 24_000_000:
                raise ValueError("Используйте статичную обложку до 24 Мп.")
        elif raw[12:16] == b"VP8L":
            dims = int.from_bytes(raw[21:25], "little")
            if ((dims & 16383)+1) * (((dims >> 14) & 16383)+1) > 24_000_000:
                raise ValueError("Уменьшите обложку до 24 Мп.")
        elif raw[12:16] != b"VP8 " or ((int.from_bytes(raw[26:28],"little") & 16383) *
                                       (int.from_bytes(raw[28:30],"little") & 16383) > 24_000_000):
            raise ValueError("Используйте JPEG, PNG или WebP до 24 Мп.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(raw), formats=("JPEG", "PNG", "WEBP")) as img:
                if img.width * img.height > 24_000_000 or max(img.size)>12000 or getattr(img,"is_animated",False):
                    raise ValueError("Нужна статичная обложка до 24 Мп.")
                img.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
                rgba = ImageOps.exif_transpose(img).convert("RGBA")
                surface = Image.new("RGB", rgba.size, "#16161a")
                surface.paste(rgba, mask=rgba.getchannel("A"))
                data = BytesIO()
                surface.save(data, format="JPEG", quality=89)
                return data.getvalue()
    except (OSError, EOFError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ValueError("Не удалось открыть изображение. Выберите JPEG, PNG или WebP.") from exc


def _read(path, cap):
    _no_symlinks(path.absolute())
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or not 0 < info.st_size <= cap:
        raise ValueError("Некорректный файл проекта.")
    return path.read_bytes()


def _manifest(path):
    raw = json.loads(_read(path, 2 * 1024**2))
    if not isinstance(raw, list) or not all(isinstance(p, dict) for p in raw) or len(raw)>100:
        raise ValueError("Проверьте список проектов.")
    for p in raw:
        url = project_url(p.get("url"))
        if url:
            parts=urlsplit(url)
            if parts.scheme != "https" or parts.port not in (443,None) or parts.query or parts.fragment:
                raise ValueError("Для публикации используйте HTTPS-ссылку без токенов, параметров и якорей.")
    return normalize_projects(raw)


def prepare(settings, *, published=False):
    path = Path(settings.projects_json_path)
    items = _manifest(path.with_name(PUBLISHED) if published else path)
    covers, cards = {}, []
    size=0
    for p in items:
        fields = {k:p[k] for k in ("id","title","subtitle","description","url","years","tags","status","featured","sort")}
        src=p["cover"]["src"]
        if src and not BUILTIN.fullmatch(src):
            if not UPLOADED.fullmatch(src) or p["cover"]["type"]!="image":
                raise ValueError("Чтобы опубликовать обложку, выберите файл в галерее вместо внешней ссылки.")
            try:
                raw=_read(Path(settings.projects_assets_dir) / src.split("/")[-1],MAX_FILE)
                cover=cleaned_cover(raw)
            except OSError as exc:
                raise ValueError("Обложка не найдена. Выберите её заново.") from exc
            size+=len(cover)
            if size>MAX_IMAGES:
                raise ValueError("Уменьшите суммарный размер обложек.")
            covers["assets/project-"+sha256(cover).hexdigest()+".jpg"]=cover
            fields["image_hash"]=sha256(cover).hexdigest()
        fields["cover"]=dict(type="image",src=src)
        cards.append(fields)
    revision=sha256(json.dumps(cards,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    return cards,covers,revision


def _years(p):
    years = p["years"]
    return str(years["from"]) if years["from"] == years["to"] else f'{years["from"]}–{years["to"]}'


ARROW = ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" '
         'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
         '<path d="M7 17 17 7M8 7h9v9"/></svg>')


def _line(p):
    title = escape(p["title"])
    row = (f'<span class="project-year">{_years(p)}</span>'
           f'<span class="project-title">{title}</span>'
           f'<span class="project-description">{escape(p["subtitle"] or p["description"])}</span>'
           f'<span class="project-status">{STATUS[p["status"]]}</span>')
    if p["url"]:
        return (f'<a class="project-row" href="{escape(p["url"])}" target="_blank" '
                f'rel="noopener noreferrer">{row}{ARROW}</a>')
    return f'<span class="project-row project-row-static">{row}<span aria-hidden="true">—</span></span>'


def _card(p, number):
    title, sub, desc, url = (escape(p[k]) for k in ("title", "subtitle", "description", "url"))
    source = "/assets/project-"+p["image_hash"]+".jpg" if p.get("image_hash") else p["cover"]["src"]
    cover = (f'<img class="catalog-cover" loading="lazy" src="{escape(source)}" alt="">' if source else "")
    heading = (f'<a href="{url}" target="_blank" rel="noopener noreferrer">{title}{ARROW}</a>' if url else title)
    tags = "".join(f'<li>{escape(tag)}</li>' for tag in p["tags"])
    label = STATUS[p["status"]]
    return (f'<article class="entry" id="project-{escape(p["id"])}">'
            f'<div class="number">{number:02d}<span>{_years(p)}</span></div>'
            f'<div class="entry-text"><div class="entry-meta">{sub}<span>{label}</span></div>'
            f'<h2>{heading}</h2><p>{desc.replace(chr(10), "<br>")}</p>'
            f'<ul aria-label="Технологии">{tags}</ul></div>{cover}</article>')


CATALOG_STYLE = """
.catalog { padding-top:clamp(38px,7vw,100px);padding-bottom:40px }
.catalog h1 { font-size:clamp(48px,7.6vw,112px);font-weight:400;line-height:1.04;letter-spacing:-.055em;
              margin:clamp(22px,3.8vw,56px) 0 clamp(32px,5vw,72px);overflow-wrap:anywhere }
.catalog sup { font:400 14px "JetBrains Mono",monospace;color:var(--blue-soft);letter-spacing:0;vertical-align:top;display:inline-block;margin:1em 0 0 .75em }
.catalog-back {display:inline-flex;align-items:center;color:var(--muted);gap:10px;font-size:14px;text-decoration:none;min-height:44px}
.catalog-back:hover,.entry a:hover {color:var(--blue-soft)}
.catalog-back svg {width:17px;transform:rotate(-135deg)}
.entry {display:grid;grid-template-columns:clamp(75px,9vw,140px) minmax(0,1fr) minmax(0,34%);
        gap:clamp(20px,4vw,70px);border-top:1px solid var(--line);padding:clamp(30px,4vw,62px) 0;scroll-margin-top:78px}
.entry:last-child {border-bottom:1px solid var(--line)}
.entry-text {grid-column:2/-1;min-width:0;max-width:760px;overflow-wrap:anywhere}
.entry:has(.catalog-cover) .entry-text {grid-column:2}
.number,.entry li,.entry-meta span {font:400 12px/1.5 "JetBrains Mono",monospace}
.number {color:var(--blue-soft);margin-top:3px}
.number span {display:block;margin-top:8px;color:var(--muted)}
.entry-meta {display:flex;align-items:center;gap:12px 20px;flex-wrap:wrap;font-size:14px;color:var(--muted)}
.entry-meta span {color:var(--blue-soft)}
.entry h2 {margin:14px 0;font-weight:500;line-height:1.16;font-size:clamp(32px,3.8vw,60px);letter-spacing:-.05em}
.entry a {display:inline-flex;max-width:100%;gap:16px;align-items:center;text-decoration:none;transition:color .2s}
.entry a svg {flex:none;width:.65em;color:var(--blue-soft)}
.entry p {font-size:clamp(15px,1.3vw,18px);color:#afb6bf;line-height:1.65;margin:0;max-width:66ch}
.entry ul {display:flex;flex-wrap:wrap;list-style:none;padding:0;gap:6px 16px;margin:20px 0 0;color:var(--muted)}
.entry ul:empty,.entry p:empty {display:none}
.catalog-cover {width:100%;height:auto;max-height:340px;object-fit:contain;align-self:center;justify-self:end}
@media (max-width:740px) {
  .entry {display:flex;flex-direction:column;gap:14px}
  .entry .number {display:flex;justify-content:space-between;margin:0}
  .number span {margin:0}
  .entry .entry-meta {font-size:13px;gap:4px 14px}
  .entry h2 {margin:8px 0 12px}
  .entry ul {margin-top:14px}
  .catalog-cover {margin-top:8px;max-height:220px}
  .catalog {padding-top:22px}
  .catalog sup {margin-top:.6em}
}
"""


def _catalog(home, projects):
    # Reuse the verified profile's typography, header and responsive layout;
    # neither inline scripts nor profile data are copied into project records.
    base = re.search(r"<style>(.*?)</style>", home, re.S)
    menu = re.search(r'<header class="site-header">.*?</header>', home, re.S)
    footer = re.search(r'<footer class="shell footer">.*?</footer>', home, re.S)
    header = menu[0].replace('href="#', 'href="/#').replace(
        'href="/#projects"', 'href="/projects/" class="active" aria-current="page"') if menu else ""
    fonts = "".join(re.findall(r'<link [^>]+href="https://fonts\.[^>]+>', home))
    rows = "".join(_card(p, i) for i, p in enumerate(projects, 1)) or '<p>Здесь пока нет проектов.</p>'
    return (f'<!doctype html><html lang="ru"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
            '<meta name="theme-color" content="#000000"><title>Все проекты — XASS</title>'
            f'{fonts}<style>{base[1] if base else ""}{CATALOG_STYLE}</style></head>'
            f'<body id="top">{header}<main class="shell catalog">'
            f'<a class="catalog-back" href="/#projects">{ARROW}На главную</a>'
            f'<h1>Проекты<sup>{len(projects):02d}</sup></h1>{rows}</main>'
            f'{footer[0] if footer else ""}'
            '<script>(()=>{const b=document.getElementById("menuButton"),n=document.getElementById("siteNav");'
            'if(!b||!n)return;function set(open){n.classList.toggle("open",open);'
            'b.setAttribute("aria-expanded",String(open));document.body.classList.toggle("menu-open",open)}'
            'b.onclick=()=>set(!n.classList.contains("open"));n.onclick=()=>set(false);'
            'document.addEventListener("keydown",e=>{if(e.key==="Escape")set(false)})})()</script></body></html>')


def render(public, cards, covers):
    from deploy.synology.site_public import csp
    output = public.copy()
    ordered = sorted(cards, key=lambda p:not p["featured"])
    for p in ordered:
        if p["cover"]["src"] and not p.get("image_hash") and p["cover"]["src"][1:] not in public:
            raise ValueError("Исходная обложка не найдена.")
    home = public["index.html"][0].decode()
    marker = '<div class="project-list reveal" data-delay="1">'
    start = home.index(marker) + len(marker)
    end = home.index("</div>", start)
    listing = "".join(_line(p) for p in ordered)
    pages = {"index.html": home[:start]+listing+home[end:],
             "projects/index.html": _catalog(home, ordered)}
    for key, html in pages.items():
        data = html.encode("utf-8")
        tag = b'"'+sha256(data).hexdigest().encode()+b'"'
        headers = [(k,v) for k,v in public[key][1] if k.lower() not in {b"etag", b"content-security-policy"}]
        headers += [(b"etag", tag), (b"content-security-policy", csp(data))]
        output[key] = (data,headers,tag)
    for name,data in covers.items():
        tag=b'"'+sha256(data).hexdigest().encode()+b'"'
        output[name]=(data,[(b"content-type",b"image/jpeg"),(b"etag",tag),(b"cache-control",b"no-cache")],tag)
    return output


def add_catalog_entry(settings, seed):
    """One-time addition, never publish the private draft as a side effect.

    Only used by the specifically approved XASS site deployment. A later
    removal by the owner must survive a restart and an application update.
    """
    draft = Path(settings.projects_json_path)
    published = draft.with_name(PUBLISHED)
    migration = draft.with_name("backups")/"catalog"/"waevue-v1.json"
    backup_dir = Path(settings.projects_backups_dir)
    for path in (draft, published, migration, backup_dir):
        _no_symlinks(path.absolute())
    if migration.exists():
        return
    entry = dict(id="waevue", title="Waevue", url="https://waevue.cfd", status="working",
                 subtitle="VPN-сервис", description="Подключение и информация о сервисе — на waevue.cfd.",
                 years={"from":2026,"to":2026}, tags=["VPN"], sort=105, featured=False,
                 cover={"type":"image","src":""})
    def ensure(path, fallback):
        if path.exists():
            items = json.loads(_read(path, 2 * 1024**2))
        else:
            items = list(fallback)
        if not isinstance(items, list) or not all(isinstance(p, dict) for p in items):
            raise ValueError("Invalid project catalog")
        if any(str(p.get("url") or "").lower().rstrip("/") in {
                "waevue.cfd","https://waevue.cfd","https://www.waevue.cfd"} for p in items):
            return
        if len(items) >= 100 or any(p.get("id") == "waevue" for p in items):
            raise ValueError("Review existing Waevue entry before adding")
        items.append(entry)
        _no_symlinks(path.with_suffix(".json.tmp").absolute())
        backup_json_file(path, backup_dir, "catalog" if path == published else "draft")
        _atomic_write_json(path, items)
    ensure(draft, seed)
    ensure(published, seed)
    _no_symlinks(migration.with_suffix(".json.tmp").absolute())
    _atomic_write_json(migration, {"schema":1,"applied":True})


class PublicProjects:
    """One web process; only switch to an explicitly confirmed, complete preview."""
    def __init__(self, base, settings, *, seed=None):
        import asyncio
        self.base, self.settings, self.lock = base, settings, asyncio.Lock()
        self.path=Path(settings.projects_json_path).with_name(PUBLISHED)
        self.files=base
        self.revision=None
        # If a publication is missing or fails validation, retain the approved
        # public home and build its catalog in the same style, never from a draft.
        if seed is not None:
            self.files=render(base,normalize_projects(seed),{})
        if self.path.is_file():
            try:
                cards,covers,revision=prepare(settings,published=True)
                self.files=render(base,cards,covers)
                self.revision=revision
            except (OSError,ValueError,TypeError,KeyError):
                # The verified public snapshot stays usable even when a draft asset is gone.
                return

    def _checked(self):
        cards,covers,revision=prepare(self.settings)
        files=render(self.base,cards,covers)
        return cards,files,revision

    def preview(self):
        cards,_,revision=self._checked()
        return dict(ok=True,projects=cards,revision=revision,current=revision==self.revision)

    def publish(self, expected):
        cards,files,revision=self._checked()
        if revision!=expected:
            raise ValueError("Проекты изменились. Обновите предпросмотр перед публикацией.")
        if revision!=self.revision:
            _no_symlinks(self.path.absolute())
            _no_symlinks(self.path.with_suffix(".json.tmp").absolute())
            backup_json_file(self.path,Path(self.settings.projects_backups_dir),"public")
            _atomic_write_json(self.path,cards)
            self.files,self.revision=files,revision
        return dict(ok=True,revision=revision,count=len(cards))
