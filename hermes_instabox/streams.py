"""Short-lived OpenSSH credentials for Hermes's binary process streams."""

import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from instabox import InstaboxError

# Hermes passes separate argv words to plugin prefixes. OpenSSH joins them
# with spaces, so quote the remote command once, immediately before exec.
_LAUNCH = """
import os, shlex, sys
i = sys.argv.index('--')
ssh = sys.argv[1:i]
os.execv(ssh[0], ssh + [shlex.join(sys.argv[i+1:])])
"""


class Streams:
    def __init__(self, client, machine_id):
        self.client = client
        self.machine_id = machine_id
        self.directory = tempfile.TemporaryDirectory(prefix="hermes-instabox-")
        self.key = Path(self.directory.name) / "identity"
        self.hosts = self.key.with_name("known_hosts")
        self.refresh_at = 0
        self.lock = threading.Lock()
        self.ssh = shutil.which("ssh")

    def close(self):
        self.directory.cleanup()

    def _renew(self):
        if not self.ssh or not shutil.which("ssh-keygen"):
            raise InstaboxError("Install OpenSSH client tools to use InstaBox streams.")
        if not self.key.exists():
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "hermes",
                            "-f", str(self.key)], check=True, stdin=subprocess.DEVNULL, timeout=15)
        self.client.machines.ensure_running(self.machine_id, timeout=120)
        connection = self.client.issue_certificate(self.machine_id, self.key.with_suffix(".pub").read_text())
        host, port = connection["host"], int(connection["port"])
        trust = connection["hostTrust"]
        if (connection["machineId"] != self.machine_id or connection["username"] != self.machine_id
                or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", host)
                or not 0 < port <= 65535 or trust["type"] != "ca"):
            raise InstaboxError("Invalid SSH connection details from InstaBox")
        address = host if port == 22 else f"[{host}]:{port}"
        self.hosts.write_text(f"@cert-authority {address} {trust['publicKey'].strip()}\n")
        self.key.with_name("identity-cert.pub").write_text(connection["certificate"].strip() + "\n")
        self.destination = ["-p", str(port), "-l", self.machine_id, host]
        self.refresh_at = time.monotonic() + 480

    def exec_prefix(self, *, user=None, interactive=True):
        with self.lock:
            if time.monotonic() >= self.refresh_at:
                self._renew()
        return [
            sys.executable, "-I", "-S", "-c", _LAUNCH,
            self.ssh, "-F", "none", "-T", "-oBatchMode=yes", "-oIdentitiesOnly=yes",
            "-oIdentityAgent=none", "-oStrictHostKeyChecking=yes", "-oGlobalKnownHostsFile=none",
            f"-oUserKnownHostsFile={self.hosts}", "-oConnectTimeout=15",
            "-oServerAliveInterval=20", "-oServerAliveCountMax=3",
            "-i", str(self.key), *self.destination, "--",
        ]
