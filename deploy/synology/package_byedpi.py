"""Build a no-pull, non-root Linux/amd64 XASS Telegram sidecar from a verified release."""
from __future__ import annotations

import argparse
import hashlib
from io import BytesIO
import json
from pathlib import Path
import struct
import tarfile

VERSION = "0.17.3"
ASSET = "byedpi-17.3-x86_64.tar.gz"
RELEASE_SHA = "98f73c32eacb571ebd88d790f6376ed9e70f02d44c1fe862472ecea75cd7117d"
BINARY_SHA = "c70e87c6168af1832b21641a98bb53e3500b1daf6a5df8bfd22fac4a9294abda"
LICENSE_SHA = "18c854c6c25dffefe4b522cf1bdf5d15278a25ca785948258bddb94393f575eb"
ROUTE = "byedpi://127.0.0.1:1080"
ARGS = ["--ip", "127.0.0.1", "--port", "1080", "--http-connect", "--no-udp", "--no-ipv6",
        "--conn-ip", "0.0.0.0", "--max-conn", "48", "--debug", "0", "--tlsrec", "3+s"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def put(target, name, data, mode=0o444):
    info = tarfile.TarInfo(name)
    info.mode = mode
    info.size = len(data)
    target.addfile(info, BytesIO(data))


def require(ok, reason="Unexpected content"):
    if not ok:
        raise ValueError(reason)


def make_image(folder):
    archive = (folder / ASSET).read_bytes()
    license_text = (folder / "byedpi-17.3-LICENSE").read_bytes()
    require(sha(archive) == RELEASE_SHA and sha(license_text) == LICENSE_SHA, "Release hash mismatch")
    with tarfile.open(fileobj=BytesIO(archive), mode="r:gz") as src:
        item, = src.getmembers()
        require(item.name == "ciadpi-x86_64" and item.isfile() and item.size == 154064)
        binary = src.extractfile(item).read()
    require(sha(binary) == BINARY_SHA and binary[:6] == b"\x7fELF\x02\x01")
    require(struct.unpack_from("<H", binary, 18)[0] == 62, "Require Linux amd64")
    offset, = struct.unpack_from("<Q", binary, 32)
    size, count = struct.unpack_from("<HH", binary, 54)
    require(not {2, 3}.intersection(struct.unpack_from("<I", binary, offset+size*i)[0] for i in range(count)),
            "Require a static binary")
    layer = BytesIO()
    with tarfile.open(fileobj=layer, mode="w:") as t:
        put(t, "ciadpi", binary, 0o555)
        put(t, "LICENSE", license_text)
    data = layer.getvalue()
    layer_id = sha(data)
    config = encode({
        "architecture": "amd64", "os": "linux",
        "config": {"User": "65532:65532", "WorkingDir": "/", "Entrypoint": ["/ciadpi"], "Cmd": ARGS,
                   "Labels": {"org.opencontainers.image.source": "https://github.com/hufrea/byedpi",
                              "org.opencontainers.image.version": VERSION,
                              "org.opencontainers.image.licenses": "MIT", "io.xass.asset.sha256": RELEASE_SHA}},
        "rootfs": {"type": "layers", "diff_ids": ["sha256:" + layer_id]},
        "history": [{"created_by": "XASS Telegram local CONNECT " + VERSION}],
    })
    config_id = sha(config)
    tag = "xass-byedpi:" + VERSION + "-" + config_id[:12]
    manifest = [{"RepoTags": [tag], "Config": config_id + ".json", "Layers": [layer_id + "/layer.tar"]}]
    target = folder / ("XASS-ByeDPI-" + VERSION + ".docker.tar")
    with tarfile.open(target, "x:") as t:
        entry = tarfile.TarInfo(layer_id)
        entry.type, entry.mode = tarfile.DIRTYPE, 0o755
        t.addfile(entry)
        put(t, layer_id + "/layer.tar", data)
        put(t, config_id + ".json", config)
        put(t, "manifest.json", encode(manifest))
    with tarfile.open(target, "r:") as t:
        require(json.loads(t.extractfile("manifest.json").read()) == manifest)
        require(sha(t.extractfile(manifest[0]["Config"]).read()) == config_id)
        require(sha(t.extractfile(manifest[0]["Layers"][0]).read()) == layer_id)
    return {"tag": tag, "sha256": sha(target.read_bytes()), "bytes": target.stat().st_size}


def telegram_project(image, byedpi, index, *, live_service=None):
    """The proxy owns the private bridge namespace. Only the XASS worker joins it."""
    common = {"pull_policy": "never", "read_only": True, "cap_drop": ["ALL"],
              "pids_limit": 64, "security_opt": ["no-new-privileges:true"]}
    live = live_service is not None
    proxy = {**common, "image": byedpi, "network_mode": "bridge", "mem_limit": "32m",
             "restart": "unless-stopped" if live else "no", "user": "65532:65532"}
    worker = {**common, "entrypoint": ["/usr/local/bin/python", "-I", "-B", "-u", "/opt/xass/nas.py"],
              "depends_on": ["byedpi"], "network_mode": "service:byedpi", "image": image,
              "mem_limit": "512m", "tmpfs": ["/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777"],
              "environment": {"XASS_PACK_INDEX": index, "XASS_TELEGRAM_PROXY": ROUTE},
              "user": "65532:65532", "command": ["check-telegram-route"], "restart": "no"}
    if live:
        import re
        require(live_service["command"] == ["bots", "live", "telegram"] and
                live_service["network_mode"] == "bridge" and live_service["read_only"] is True)
        user = live_service["user"]
        require(re.fullmatch(r"[1-9]\d*:[1-9]\d*", user))
        mounts = live_service["volumes"]
        require(len(mounts) == 3 and {m["target"]: m["read_only"] for m in mounts} ==
                {"/srv/recovery": True, "/run/xass": True, "/srv/live": False})
        for m in mounts:
            require(m["type"] == "bind" and m["bind"] == {"create_host_path": False}
                    and m["source"].startswith("/volume") and "/../" not in m["source"]
                    and set(m) == {"type", "target", "source", "read_only", "bind"})
        old = live_service["environment"]
        require(old["XASS_SOURCE_STOPPED"] == "yes" and old["XASS_TIMEZONE"] == "Europe/Moscow")
        for key in ("XASS_BASE_DB", "XASS_BASE_INDEX", "XASS_BASE_MANIFEST", "XASS_SEALED_SHA256"):
            require(re.fullmatch(r"[0-9a-f]{64}", old[key]))
            worker["environment"][key] = old[key]
        worker["environment"].update(XASS_SOURCE_STOPPED="yes", XASS_TIMEZONE="Europe/Moscow")
        worker.update(user=user, volumes=mounts, command=["bots", "live", "telegram"],
                      restart="unless-stopped", stop_grace_period="45s")
    return {"services": {"byedpi": proxy, "telegram" if live else "check": worker}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    print(json.dumps(make_image(args.folder)))
