"""Offline contract of the one-shot DSM diagnostic; never run it against a NAS."""
from pathlib import Path
import shutil
import subprocess
import unittest

CHECK = Path(__file__).resolve().parents[1] / "deploy/synology/compare-egress.sh"
SH = shutil.which("sh")
if not SH and Path("C:/Program Files/Git/bin/bash.exe").is_file():
    SH = "C:/Program Files/Git/bin/bash.exe"


class Compare(unittest.TestCase):
    @unittest.skipUnless(SH, "requires POSIX sh")
    def test_synthetic_curl_phases(self):
        script = CHECK.read_text(encoding="ascii")
        fake = """
curl() {
    case "$*" in
      *--noproxy*--proto*=https*--head*--silent*--output*/dev/null*--connect-timeout*--max-time*--write-out*https://*:443/) ;;
      *) return 99 ;;
    esac
    printf '%s' "$timing"
    return "$outcome"
}
docker() {
    echo 'XASS docker_exec_unavailable'
    return 0
}
"""
        tests = [
            (6, "0.000000 0.000000 0.000000 000", "DNS=failed"),
            (7, "0.000012 0.000000 0.000000 000", "DNS=ok TCP=failed"),
            (28, "0.000000 0.000000 0.000000 000", "DNS=timeout"),
            (28, "0.000012 0.000000 0.000000 000", "DNS=ok TCP=timeout"),
            (28, "0.000012 0.001000 0.000000 000", "DNS=ok TCP=ok TLS=timeout"),
            (60, "0.000012 0.001000 0.000000 000", "DNS=ok TCP=ok TLS=failed"),
            (28, "0.000012 0.001000 0.050000 000", "DNS=ok TCP=ok TLS=ok HTTP=timeout"),
            (0, "0.000012 0.001000 0.050000 403", "DNS=ok TCP=ok TLS=ok HTTP=403"),
        ]
        self.assertIn("curl -q -4 --proxy ''", script)
        self.assertNotIn("--insecure", script)
        self.assertNotIn(" -k", script)
        self.assertNotIn("sudo ", "\n".join(line for line in script.splitlines() if not line.startswith("#")))
        self.assertIn("docker exec -i xass-live-telegram-1", script)
        # PATH is intentionally empty: no real binary can run even if a fixture fails.
        checks = ["PATH=/nonexistent", fake]
        checks.extend(f"outcome={rc}\ntiming='{times}'\n(\n{script}\n)" for rc, times, _ in tests)
        result = subprocess.run([SH, "-s"], input="\n".join(checks), capture_output=True,
                                text=True, timeout=30, check=True)
        self.assertEqual(result.stderr, "")
        rows = result.stdout.splitlines()
        for i, (rc, _, expected) in enumerate(tests):
            self.assertEqual(rows[i*3:i*3+3], [
                f"DSM api.telegram.org {expected} curl={rc}", f"DSM discord.com {expected} curl={rc}",
                "XASS docker_exec_unavailable"])
