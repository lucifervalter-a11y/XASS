#!/bin/sh
# One-shot comparison; no bot endpoints with secrets, no changes to DSM/Docker.
# Run on DSM via sh (no sudo required for the host measurements).
export LC_ALL=C
unset SSLKEYLOGFILE
probe_host() {
    addr=$1
    if ! command -v curl >/dev/null 2>&1; then
        printf 'DSM %s missing_curl\n' "$addr"
        return
    fi
    timings=$(curl -q -4 --proxy '' --noproxy '*' --proto '=https' --head \
        --silent --output /dev/null --connect-timeout 8 --max-time 12 \
        --write-out '%{time_namelookup} %{time_connect} %{time_appconnect} %{http_code}' \
        "https://$addr:443/")
    result=$?
    set -- $timings
    case "$result" in
      0)  stage="DNS=ok TCP=ok TLS=ok HTTP=$4" ;;
      6)  stage="DNS=failed" ;;
      7)  stage="DNS=ok TCP=failed" ;;
      35|51|60|83|90|91) stage="DNS=ok TCP=ok TLS=failed" ;;
      77) stage="TLS=local_CA_error" ;;
      28|52|55|56)
        case "$result" in 28) why=timeout ;; *) why=closed ;; esac
        case "$3" in
          0|0.000000|'')
            case "$2" in
              0|0.000000|'')
                case "$1" in
                  0|0.000000|'') stage="DNS=$why" ;;
                  *) stage="DNS=ok TCP=$why" ;;
                esac ;;
              *) stage="DNS=ok TCP=ok TLS=$why" ;;
            esac ;;
          *) stage="DNS=ok TCP=ok TLS=ok HTTP=$why" ;;
        esac ;;
      *) stage="unclassified" ;;
    esac
    printf 'DSM %s %s curl=%s\n' "$addr" "$stage" "$result"
}
probe_host api.telegram.org
probe_host discord.com
# The installed XASS worker uses its own default bridge and Python in /usr/local.
PATH="$PATH:/usr/local/bin:/var/packages/ContainerManager/target/usr/bin"
export PATH
if ! command -v docker >/dev/null 2>&1; then
    echo "XASS docker_unavailable"
    exit 2
fi
if ! docker exec -i xass-live-telegram-1 /usr/local/bin/python -I -B -u - 2>/dev/null <<'PY'
import os, socket, ssl
os.environ.pop("SSLKEYLOGFILE", None)

def probe(host):
    status = []
    step = "DNS"
    try:
        addr = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)[0][4]
        status.append("DNS=ok")
        step = "TCP"
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as conn:
            conn.settimeout(8)
            conn.connect(addr)
            status.append("TCP=ok")
            step = "TLS"
            with ssl.create_default_context().wrap_socket(conn, server_hostname=host) as stream:
                status.append("TLS=ok")
                step = "HTTP"
                stream.sendall(("HEAD / HTTP/1.1\r\nHost: " + host + "\r\nConnection: close\r\n\r\n").encode("ascii"))
                result = stream.recv(128).split()
                code = result[1] if len(result) > 1 and result[0].startswith(b"HTTP/") else b""
                status.append("HTTP=" + (code.decode("ascii") if code.isdigit() and len(code) == 3 else "unknown"))
    except (OSError, IndexError) as exc:
        status.append(step + "=" + type(exc).__name__)
    print("XASS", host, *status)

for endpoint in ("api.telegram.org", "discord.com"):
    probe(endpoint)
PY
then
    echo "XASS docker_exec_unavailable"
    exit 3
fi
