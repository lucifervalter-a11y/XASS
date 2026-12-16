"""Reproducible, script-free package. No dependency on dpkg at build time."""
import io
import lzma
from pathlib import Path
import sys
import tarfile


ROOT = Path(__file__).resolve().parent
VERSION = "0.22.0"
CONTROL = f"""Package: xass-studio
Version: {VERSION}
Architecture: all
Maintainer: XASS <xass@localhost>
Section: utils
Priority: optional
Depends: python3 (>= 3.9), python3-gi, gir1.2-gtk-4.0, libgtk-4-media-gstreamer
Recommends: gstreamer1.0-plugins-good
Description: XASS Linux preview, private music and foreground status
 Local audio queue, opt-in manual connection status and XASS web links.
"""


def archive(entries):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for path, data, mode in entries:
            record = tarfile.TarInfo("./" + path)
            record.size, record.mode = len(data), mode
            record.uname = record.gname = "root"
            tar.addfile(record, io.BytesIO(data))
    return lzma.compress(out.getvalue(), preset=4)


def package():
    desktop = "site.redvps.XassStudio"
    payload = archive([
        ("usr/bin/xass-studio", (ROOT/"xass_studio.py").read_text(encoding="utf-8").encode(), 0o755),
        ("usr/share/applications/" + desktop + ".desktop", (ROOT/(desktop+".desktop")).read_text(encoding="utf-8").encode(), 0o644),
        ("usr/share/icons/hicolor/192x192/apps/" + desktop + ".png",
         (ROOT.parents[1]/"assets/xass-app-icon-192.png").read_bytes(), 0o644),
    ])
    control = archive([("control", CONTROL.encode(), 0o644)])
    result = bytearray(b"!<arch>\n")
    for name, body in [("debian-binary", b"2.0\n"), ("control.tar.xz", control), ("data.tar.xz", payload)]:
        header = f"{name+'/':16}{0:<12}{0:<6}{0:<6}{'100644':8}{len(body):<10}`\n"
        assert len(header) == 60
        result.extend(header.encode() + body + (b"\n" if len(body) % 2 else b""))
    return bytes(result)


if __name__ == "__main__":
    dest = Path(sys.argv[1])
    dest.mkdir(parents=True, exist_ok=True)
    target = dest/f"xass-studio_{VERSION}_all.deb"
    target.write_bytes(package())
    print(target)
