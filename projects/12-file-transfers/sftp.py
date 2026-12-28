"""Use the sftp program of this computer, the way a partner's script would."""

import base64
import hashlib
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Partner:
    """A user of the server. The private key never leaves the folder it was made in."""

    name: str
    host: str
    key: Path
    known_hosts: Path
    port: int = 22

    def run(self, *commands: str) -> tuple[bool, str]:
        """Sign in and run commands. Stops at the first that fails. Returns success and output."""
        options = {
            "BatchMode": "yes",  # never ask for anything
            "ConnectTimeout": "20",
            "IdentitiesOnly": "yes",  # offer this key only, not the ones of the person testing
            "StrictHostKeyChecking": "yes",  # refuse a server that is not in known_hosts
            "UserKnownHostsFile": str(self.known_hosts),
        }
        arguments = [part for name, value in options.items() for part in ("-o", f"{name}={value}")]
        done = subprocess.run(
            ["sftp", "-F", "/dev/null", "-i", str(self.key), "-P", str(self.port), *arguments]
            + ["-b", "-", f"{self.name}@{self.host}"],
            input="\n".join(commands) + "\n",
            capture_output=True,
            text=True,
            timeout=120,
        )
        lines = [line for line in done.stdout.splitlines() if not line.startswith("sftp> ")]
        return done.returncode == 0, "\n".join([*lines, done.stderr]).strip()


def make_key(path: Path) -> str:
    """Make a pair of SSH keys. Returns the public one."""
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", path.name, "-f", str(path)],
        check=True,
    )
    return path.with_suffix(".pub").read_text().strip()


def host_keys(host: str, port: int = 22) -> list[str]:
    """The keys a server shows to strangers, as lines for known_hosts."""
    done = subprocess.run(
        ["ssh-keyscan", "-T", "10", "-p", str(port), host], capture_output=True, text=True
    )
    return [line for line in done.stdout.splitlines() if line and not line.startswith("#")]


def fingerprint(line: str) -> str:
    """The short form of a key in known_hosts, written as ssh and AWS do."""
    digest = hashlib.sha256(base64.b64decode(line.split()[2])).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")
