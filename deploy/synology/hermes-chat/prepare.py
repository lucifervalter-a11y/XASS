"""Produce a separate opt-in DSM project; never modify a running release or profile."""
import hashlib
import json
from pathlib import Path
import re
import sys


def create(release, image, base):
    if not re.fullmatch(r"[a-z0-9][a-z0-9./:_-]*@sha256:[0-9a-f]{64}", image):
        raise ValueError("use the approved Hermes image by digest")
    if not re.fullmatch(r"/volume[1-9]\d*/(?:[A-Za-z0-9_-]+/)+xass-hermes-chat",base):
        raise ValueError("choose a separate private xass-hermes-chat directory")
    spec = json.loads((release/"XASS-22-Original-Web-DSM.yaml").read_bytes())
    if set(spec["services"]) != {"web"}:
        raise ValueError("not a standalone XASS Web project")
    web = spec["services"]["web"]
    if (web["network_mode"] != "bridge" or len(web["ports"]) != 1
        or not re.fullmatch(r"127\.0\.0\.1:\d+:8080/tcp",web["ports"][0])
        or not web["read_only"] or web["environment"].get("XASS_HERMES_CHAT_KEY")
        or not re.fullmatch(r"[1-9]\d*:[1-9]\d*",web["user"])
        or hashlib.sha256((release/"XASS-original.zip").read_bytes()).hexdigest() != web["environment"]["XASS_CODE"]):
        raise ValueError("unverified XASS Web package")
    for item in web["volumes"]:
        root = item["source"].rstrip("/") + "/"
        if (base+"/").startswith(root) or root.startswith(base+"/"):
            raise ValueError("keep the new profile separate from XASS data")
    secret = dict(type="bind",source=base+"/service.key",target="/run/secrets/xass_chat",read_only=True)
    vpn = json.loads((release/"XASS-23-Original-Telegram-DSM.yaml").read_bytes())["services"]["vpn"]
    if (vpn["image"] != web["image"] or vpn["network_mode"] != "bridge" or vpn["user"] != web["user"]
        or vpn["command"] != ["vpn-serve"] or vpn.get("ports") or vpn.get("privileged")
        or not vpn["read_only"] or vpn["cap_drop"] != ["ALL"] or len(vpn["volumes"]) != 1
        or vpn["volumes"][0]["target"] != "/run/vpn" or not vpn["volumes"][0]["read_only"]
        or set(vpn["environment"]) != {"XASS_PACK_INDEX","XASS_VPN_PROFILE_SHA256"}):
        raise ValueError("unverified XASS integration route")
    def mount(folder,target,readonly=True):
        return dict(type="bind",source=base+"/"+folder,target=target,read_only=readonly)
    web["volumes"].extend([secret.copy(),mount("api","/run/chat-api")])
    web["environment"].update(XASS_HERMES_CHAT_ENABLED="true",XASS_HERMES_CHAT_KEY_FILE=secret["target"],
                              XASS_HERMES_CHAT_SOCKET="/run/chat-api/chat.sock")
    spec["services"]["chatvpn"] = vpn
    spec["services"]["channel"] = {
        "image":vpn["image"],"network_mode":"service:chatvpn","user":web["user"],
        "pull_policy":"never","restart":"on-failure:3","read_only":True,"pids_limit":32,
        "mem_limit":"96m","cap_drop":["ALL"],"security_opt":["no-new-privileges:true"],
        "depends_on":["chatvpn"],
        "volumes":[mount("relay.py","/srv/relay.py"),mount("route","/run/chat-route",False)],
        "entrypoint":["/usr/local/bin/python","-I","-B","/srv/relay.py"],"command":[],
    }
    spec["services"]["chat"] = {
        "image":image,"network_mode":"none","user":web["user"],"read_only":True,
        "depends_on":["channel"],"cap_drop":["ALL"],"security_opt":["no-new-privileges:true"],
        "restart":"on-failure:3","mem_limit":"768m","pids_limit":96,
        "working_dir":"/opt/data",
        "environment":{"HERMES_HOME":"/opt/data","HERMES_TELEMETRY_ENABLED":"false",
                       "HTTPS_PROXY":"http://127.0.0.1:17890","NO_PROXY":"127.0.0.1,localhost",
                       "https_proxy":"http://127.0.0.1:17890","no_proxy":"127.0.0.1,localhost",
                       "HERMES_SKIP_UPDATE_CHECK":"1","XDG_CACHE_HOME":"/tmp/cache","HOME":"/opt/data"},
        "tmpfs":["/tmp:rw,noexec,nosuid,nodev,size=128m,mode=1777"],
        "volumes":[secret,mount("profile","/opt/data",False),mount("api","/run/chat-api",False),
                   mount("route","/run/chat-route"),mount("serve.py","/srv/chat/serve.py"),
                   mount("relay.py","/srv/chat/relay.py")],
        "entrypoint":["/opt/hermes/.venv/bin/python","-I","-B","/srv/chat/serve.py"],"command":[],
    }
    return spec


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit("prepare.py RELEASE_DIRECTORY APPROVED_IMAGE@sha256:DIGEST NAS_PRIVATE_DIRECTORY")
    output = create(Path(sys.argv[1]),sys.argv[2],sys.argv[3])
    with Path("XASS-optional-Web-Hermes.yaml").open("x", encoding="utf-8") as file:
        json.dump(output,file,indent=2,ensure_ascii=False)
        file.write("\n")
