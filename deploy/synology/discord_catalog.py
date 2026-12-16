"""Small, replace-only music projection for a separate, read-only Discord reader."""
from contextlib import closing
import logging
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time

NAME = "music.db"
COLUMNS = "id,title,artist,storage_name,duration"
FORMAT = "xass-music-v1"
TITLE = re.compile(r"[a-z0-9]{32}\.(?:mp3|wav|flac|ogg|m4a)\Z")


class MissingCatalog(Exception):
    pass


def fresh(path):
    try:
        if path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1:
            with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                form, stamp = db.execute("SELECT kind,updated FROM status").fetchone()
                return form == FORMAT and type(stamp) is int and -2 <= time.time()-stamp <= 65
    except (ValueError,TypeError,sqlite3.Error,OSError):
        pass
    return False


def export(source, folder):
    if (source.is_symlink() or not source.is_file() or source.stat().st_nlink!=1
            or not folder.is_dir() or folder.is_symlink() or source.parent == folder):
        raise MissingCatalog()
    file = folder / NAME
    if file.is_symlink() or (file.exists() and (not file.is_file() or file.stat().st_nlink != 1)):
        raise MissingCatalog()
    with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro",uri=True,timeout=4)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        items = db.execute(f"SELECT {COLUMNS} FROM music_tracks WHERE deleted=0 ORDER BY id LIMIT 100001").fetchall()
        if len(items)>100000:
            raise MissingCatalog()
        tracks=[(i, str(title or "")[:240], str(artist or "")[:240], path, duration)
                for i,title,artist,path,duration in items if type(path) is str and TITLE.fullmatch(path)]
    fd, temp = tempfile.mkstemp(prefix=".index-",dir=folder)
    os.close(fd)
    try:
        with closing(sqlite3.connect(temp)) as out:
            out.execute("PRAGMA journal_mode=MEMORY")
            out.execute("PRAGMA synchronous=FULL")
            with out:
                out.execute("CREATE TABLE status(kind TEXT,updated INTEGER)")
                out.execute("INSERT INTO status VALUES(?,?)",(FORMAT,int(time.time())))
                out.execute("CREATE TABLE music_tracks(id INTEGER PRIMARY KEY,title TEXT,artist TEXT,"
                            "storage_name TEXT,duration REAL,album TEXT DEFAULT '',favorite INTEGER DEFAULT 0,"
                            "deleted INTEGER DEFAULT 0,size INTEGER DEFAULT 0,mime TEXT DEFAULT '')")
                out.executemany(f"INSERT INTO music_tracks({COLUMNS}) VALUES(?,?,?,?,?)",tracks)
        if not fresh(Path(temp)):
            raise MissingCatalog()
        os.replace(temp,file)
    finally:
        Path(temp).unlink(missing_ok=True)
    return len(tracks)


def run():
    from deploy.synology.acceptance import isolated
    isolated()
    root, target=Path("/source"), Path("/catalog")
    os.umask(0o077)
    if (not os.statvfs(root).f_flag & os.ST_RDONLY or target.stat().st_uid!=os.geteuid()
            or any((root/k).exists() for k in (".env",".migration-pending","data/.migration-pending"))
            or not (root/".xass-telegram-copy-v1").is_file() or os.geteuid()==0):
        raise MissingCatalog()
    while True:
        try:
            export(root/"data/serverredus.db",target)
        except (sqlite3.Error, OSError, MissingCatalog):
            logging.warning("Music projection failed; expired catalog will be refused")
        time.sleep(20)
