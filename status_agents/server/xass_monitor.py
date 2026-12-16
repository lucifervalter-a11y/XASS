#!/usr/bin/env python3
"""XASS · Linux server monitor. Python 3.9+; outbound HTTPS only, no commands."""
import argparse
import getpass
import http.client
import json
import os
from pathlib import Path
import random
import re
import shutil
import ssl
import stat
import sys
import time
from urllib.parse import urlsplit

CLAIM = "/agent/pair/claim"
CONFIG = Path.home()/".config"/"xass-monitor"/"device.json"


class Notice(Exception):
    pass


class Revoked(Notice):
    pass


def target(url):
    try:
        parts = urlsplit(url)
        if (parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/")
                or parts.username is not None or not 1 <= (443 if parts.port is None else parts.port) <= 65535
                or any(c in url for c in ("?", "#", "\\", "%")) or any(ord(c) < 33 for c in url)):
            raise ValueError
        return parts
    except (ValueError, UnicodeError):
        raise Notice("Нужен адрес HTTPS без пути, логина и параметров.") from None


def request(url, path, payload=None, key=None):
    parts = target(url)
    connection = http.client.HTTPSConnection(parts.hostname, parts.port or 443, timeout=12,
                                              context=ssl.create_default_context())
    try:
        headers = {"Accept":"application/json","Content-Type":"application/json"}
        if key:
            headers["X-API-Key"] = key
        connection.request("HEAD" if payload is None else "POST", path,
                           None if payload is None else json.dumps(payload).encode(), headers)
        result = connection.getresponse()
        if payload is None:
            if result.status != 204 or result.getheader("X-XASS-Server-Monitor") != "1":
                raise Notice("Сервер не подтвердил режим мониторинга. Обновите XASS до 0.22 или новее.")
            return {}
        if result.status in (401,403) and key:
            raise Revoked("Ключ отключён. Выполните новую привязку.")
        if result.status != 200:
            if path == CLAIM and result.status == 400:
                raise Notice("Код истёк, использован или выпущен не для сервера.")
            raise Notice("XASS не принял запрос: HTTP " + str(result.status))
        raw=result.read(65537)
        if len(raw) > 65536:
            raise Notice("Слишком большой ответ сервера.")
        data=json.loads(raw)
        if not isinstance(data, dict) or data.get("ok") is not True:
            raise Notice("Сервер не подтвердил запрос.")
        return data
    except (OSError,ValueError,http.client.HTTPException,RecursionError):
        raise Notice("Нет подтверждения от XASS. Проверьте сеть и TLS.") from None
    finally:
        connection.close()


def validate(record):
    if (not isinstance(record,dict) or not isinstance(record.get("name"),str)
            or not 1 <= len(record["name"]) <= 128 or not record["name"].isprintable()
            or not isinstance(record.get("key"),str) or not re.fullmatch(r"ag_[a-zA-Z0-9_-]{20,128}",record["key"])
            or not isinstance(record.get("server"),str)):
        raise Notice("Некорректная запись привязки.")
    target(record["server"])
    return record


def private_dir(config):
    config.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    st=config.parent.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.geteuid() or st.st_mode & 0o077:
        raise Notice("Каталог настроек должен принадлежать этому пользователю и иметь права 0700.")


def pair(server, name, config, *, ask=getpass.getpass, call=request):
    private_dir(config)
    if os.path.lexists(config):
        raise Notice("Привязка уже существует. Не перезаписываю её. Сначала отзовите прежний ключ.")
    if not 1 <= len(name.strip()) <= 96 or not name.isprintable():
        raise Notice("Задайте собственное имя сервера до 96 символов.")
    target(server)
    call(server, CLAIM)
    code=ask("Код сервера из XASS (не отображается): ").strip()
    if not re.fullmatch(r"[a-zA-Z0-9 -]{6,32}", code):
        raise Notice("Неверный формат одноразового кода.")
    response=call(server,CLAIM,{"pair_code":code,"source_name":name.strip(),"source_type":"SERVER_AGENT",
                                "status_only":True})
    if response.get("status_only") is not True or response.get("source_type")!="SERVER_AGENT":
        raise Notice("Сервер не подтвердил ограниченную привязку.")
    record=validate({"server":server,"name":response.get("source_name"),"key":response.get("agent_api_key")})
    fd=os.open(config,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"w",encoding="utf-8") as f:
        json.dump(record,f)
        f.flush()
        os.fsync(f.fileno())
    return record


def read_config(path):
    private_dir(path)
    fd=os.open(path, os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        st=os.fstat(f.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_size>2048 or
                st.st_uid!=os.geteuid() or st.st_mode & 0o077):
            raise Notice("Проверьте владельца и права 0600 файла привязки.")
        return validate(json.load(f))


def metrics(proc=Path("/proc")):
    def cpu():
        with (proc/"stat").open("rt",encoding="ascii") as f:
            values = list(map(int,f.readline(256).split()[1:9]))
        return sum(values),sum(values[3:5])
    try:
        start,free=cpu()
        ram={}
        with (proc/"meminfo").open("rt",encoding="ascii") as data:
            for line in data:
                if line.startswith(("MemTotal:","MemAvailable:")):
                    name,value,*_=line.split()
                    ram[name]=int(value)
        disk=shutil.disk_usage("/")
        with (proc/"uptime").open("rt",encoding="ascii") as f:
            uptime=int(float(f.readline(100).split()[0]))
        time.sleep(0.5)
        stop,idle=cpu()
        def used(available,total):
            return round(min(100,max(0,100-100*available/total)),1)
        result={"ram_used_percent":used(ram["MemAvailable:"],ram["MemTotal:"]),
                "disk_used_percent":used(disk.free,disk.total),"uptime_seconds":uptime}
        if stop>start:
            result["cpu_percent"]=used(idle-free,stop-start)
        return result
    except (OSError,ValueError,KeyError,IndexError,ZeroDivisionError,OverflowError):
        raise Notice("Недоступны показатели Linux. Для проверки используйте once --ping-only.") from None


def pulse(record, sample, *, call=request):
    response=call(record["server"],"/agent/heartbeat",{
        "source_name":record["name"],"source_type":"SERVER_AGENT","tags":["linux-server"],
        "agent_distribution":"status-only","metrics":sample
    },record["key"])
    if response.get("commands") or response.get("archive_events") or response.get("update") or response.get("installer_update"):
        raise Revoked("Неожиданные полномочия. Команды не выполняются, клиент остановлен.")


def main():
    parser=argparse.ArgumentParser(description="XASS · мониторинг Linux")
    parser.add_argument("--config",type=Path,default=CONFIG)
    sub=parser.add_subparsers(dest="action",required=True)
    enroll=sub.add_parser("pair")
    enroll.add_argument("--server",default="https://redvps.site")
    enroll.add_argument("--name",required=True)
    for mode in ("once","run"):
        sub.add_parser(mode).add_argument("--ping-only",action="store_true",help="Только доступность, без метрик")
    args=parser.parse_args()
    if sys.platform!="linux" or os.geteuid()==0:
        raise Notice("Запустите клиент как обычный пользователь Linux.")
    if args.action=="pair":
        if not sys.stdin.isatty():
            raise Notice("Одноразовый код вводится в терминале вручную.")
        pair(args.server,args.name,args.config)
        print("Привязка сохранена. Проверьте отправку командой once.")
        return
    record=read_config(args.config)
    failures=0
    while True:
        try:
            pulse(record,{} if args.ping_only else metrics())
            if failures or args.action=="once":
                print("XASS принял статус.", flush=True)
            if args.action=="once":
                return
            failures=0
            delay=60
        except Revoked:
            raise
        except Notice as error:
            if args.action=="once":
                raise
            failures+=1
            delay=min(300,5 * 2**min(6,failures-1))+random.randint(0,4)
            print(f"{error} Повтор через {delay} с.",file=sys.stderr,flush=True)
        time.sleep(delay)


if __name__=="__main__":
    try:
        main()
    except Notice as error:
        print(error,file=sys.stderr)
        raise SystemExit(2)
    except (KeyboardInterrupt,EOFError):
        raise SystemExit(130)
    except (OSError,ValueError,RecursionError):
        print("Проверьте файл привязки и доступ к нему.",file=sys.stderr)
        raise SystemExit(2)
