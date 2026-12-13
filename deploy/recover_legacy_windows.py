#!/usr/bin/env python3
"""Offline recovery utility. No bot startup, credentials on command lines, or remote access."""
import argparse
import getpass
import json
import os
from pathlib import Path
import secrets
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.legacy_recovery import check, convert, digest
from app.services.recovery_envelope import SIDECAR, protect
from app.services.server_backup import decrypt_file, encrypt_file
from app.services.server_migration import _no_symlinks
from deploy.synology.intake import stage

ARCHIVE = "XASS-data.xass-server"
KEY = "local-key.dpapi"
MARK = "XASS offline recovery v1"


def private_directory(folder: Path):
    """Create with a protected, inheritable DACL. Do not modify any existing ACL."""
    import ntsecuritycon
    import win32api
    import win32con
    import win32file
    import win32security as ws

    _no_symlinks(folder)
    check(folder.is_absolute() and not folder.exists() and folder.parent.is_dir())
    check(win32file.GetDriveType(folder.anchor) == win32file.DRIVE_FIXED)
    check(win32api.GetVolumeInformation(folder.anchor)[4] == "NTFS")
    token = ws.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    user = ws.GetTokenInformation(token, ws.TokenUser)[0]
    acl = ws.ACL()
    acl.AddAccessAllowedAceEx(ws.ACL_REVISION, 3, ntsecuritycon.FILE_ALL_ACCESS, user)
    attrs = ws.SECURITY_ATTRIBUTES()
    attrs.bInheritHandle = False
    attrs.SECURITY_DESCRIPTOR.SetSecurityDescriptorDacl(1, acl, 0)
    attrs.SECURITY_DESCRIPTOR.SetSecurityDescriptorControl(0x1000, 0x1000)
    win32file.CreateDirectory(str(folder), attrs)
    actual = ws.GetNamedSecurityInfo(str(folder), ws.SE_FILE_OBJECT, ws.DACL_SECURITY_INFORMATION)
    dacl = actual.GetSecurityDescriptorDacl()
    check(actual.GetSecurityDescriptorControl()[0] & 0x1000)
    check(dacl and dacl.GetAceCount() == 1 and dacl.GetAce(0)[2] == user)


def read_key(folder):
    import win32crypt
    path = folder / KEY
    _no_symlinks(path)
    label, raw = win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 1)
    check(label == MARK and len(raw) >= 40)
    return raw.decode("ascii")


def build(args):
    import win32crypt
    check(not args.keys.exists() and not args.output.exists(), "Используйте две новые папки")
    check(args.keys != args.output and args.keys not in args.output.parents and args.output not in args.keys.parents)
    private_directory(args.keys)
    private_directory(args.output)
    raw = secrets.token_urlsafe(36)
    protected = win32crypt.CryptProtectData(raw.encode("ascii"), MARK, None, None, None, 1)
    with (args.keys / KEY).open("xb") as file:
        file.write(protected)
    check(secrets.compare_digest(raw, read_key(args.keys)))
    archive = args.output / ARCHIVE
    report = convert(args.source, archive, raw, pc=args.pc)
    print(json.dumps(report), flush=True)
    checksum = digest(archive)
    with (args.output / "SHA256SUMS").open("x", encoding="ascii") as file:
        file.write(f"{checksum}  {ARCHIVE}\n")
    print("SHA256", checksum, flush=True)


def verify(args):
    archive = args.output / ARCHIVE
    _no_symlinks(archive)
    _no_symlinks(args.keys)
    expected = (args.output / "SHA256SUMS").read_text(encoding="ascii").strip()
    check(expected == digest(archive) + "  " + ARCHIVE)
    check(shutil.disk_usage(args.keys).free > 3 * archive.stat().st_size + 1024**3)
    # Only ever use a fresh, private disposable directory for plaintext.
    scratch = args.keys / ("check-" + secrets.token_hex(8))
    private_directory(scratch)
    try:
        with tempfile.TemporaryDirectory(dir=scratch) as work:
            report = stage(archive, Path(work), read_key(args.keys), song=args.song, song_sha256=args.song_sha256)
            print(json.dumps({"verified": True, **report}), flush=True)
    finally:
        scratch.rmdir()


def wrap(args):
    """Make an encrypted recovery key without re-uploading the entire archive."""
    check(sys.stdin.isatty())
    source = args.output / ARCHIVE
    _no_symlinks(source)
    _no_symlinks(args.keys)
    check(not (args.output / SIDECAR).exists(), "Recovery envelope already exists")
    print("Сверяю SHA-256 исходного пакета…", flush=True)
    checksum = digest(source)
    check((args.output / "SHA256SUMS").read_text(encoding="ascii").strip() == checksum + "  " + ARCHIVE)
    password = getpass.getpass("Придумайте новый пароль восстановления (от 16 символов): ")
    check(len(password) >= 16 and password == getpass.getpass("Повторите пароль: "))
    protect(args.output / SIDECAR, checksum, read_key(args.keys), password)
    print("Файл восстановления создан и проверен. Храните пароль отдельно:", SIDECAR)


def portable(args):
    """Make an independently recoverable, password-protected copy for another machine."""
    check(sys.stdin.isatty() and not args.portable.exists())
    _no_symlinks(args.portable)
    password = getpass.getpass("Новый пароль переносимой копии (минимум 16 символов): ")
    check(len(password) >= 16 and password == getpass.getpass("Повторите пароль: "))
    scratch = args.keys / ("export-" + secrets.token_hex(8))
    private_directory(scratch)
    try:
        with tempfile.TemporaryDirectory(dir=scratch) as work:
            path = Path(work) / "verified.tar.gz"
            decrypt_file(args.output / ARCHIVE, path, password=read_key(args.keys))
            encrypt_file(path, args.portable, password=password)
            check_path = Path(work) / "second.tar.gz"
            decrypt_file(args.portable, check_path, password=password)
            check(digest(check_path) == digest(path))
            print("SHA256", digest(args.portable))
    finally:
        scratch.rmdir()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("build", "verify", "portable", "wrap"):
        command = sub.add_parser(name)
        command.add_argument("--keys", type=Path, required=True)
        command.add_argument("--output", type=Path, required=True)
        if name == "build":
            command.add_argument("--source", type=Path, required=True)
            command.add_argument("--pc", type=Path, help="Additional authorized XASS PC archive")
        if name == "portable":
            command.add_argument("--portable", type=Path, required=True)
        if name == "verify":
            command.add_argument("--song", type=Path)
            command.add_argument("--song-sha256", default="")
    args = parser.parse_args()
    try:
        {"build": build, "verify": verify, "portable": portable, "wrap": wrap}[args.action](args)
    except Exception as exc:
        # Never report values, filenames, account identifiers, database rows or credentials.
        trace = exc.__traceback__
        while trace.tb_next is not None:
            trace = trace.tb_next
        print("Recovery stopped:", type(exc).__name__, trace.tb_frame.f_code.co_name, trace.tb_lineno, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
