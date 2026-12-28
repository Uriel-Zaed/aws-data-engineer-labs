"""Test the SFTP helpers with the real ssh programs, and the settings that would cost money."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import sftp

TERRAFORM = Path(__file__).parent.parent / "projects/12-file-transfers/terraform"

needs_ssh = pytest.mark.skipif(
    not (shutil.which("ssh-keygen") and shutil.which("sftp")), reason="needs OpenSSH"
)


@needs_ssh
def test_fingerprint_is_the_one_ssh_shows(tmp_path):
    public = sftp.make_key(tmp_path / "key")
    shown = subprocess.run(
        ["ssh-keygen", "-lf", tmp_path / "key.pub"], capture_output=True, text=True, check=True
    ).stdout
    assert sftp.fingerprint(f"example.com {public}") == shown.split()[1]


@needs_ssh
def test_private_key_is_only_readable_by_its_owner(tmp_path):
    sftp.make_key(tmp_path / "key")
    assert (tmp_path / "key").stat().st_mode & 0o077 == 0


@needs_ssh
def test_a_server_that_cannot_be_reached_is_a_failure(tmp_path):
    sftp.make_key(tmp_path / "key")
    known_hosts = tmp_path / "known_hosts"
    known_hosts.touch()
    worked, output = sftp.Partner("a", "127.0.0.1", tmp_path / "key", known_hosts, 1).run("ls")
    assert not worked and output


def test_datasync_never_uses_the_expensive_mode():
    """Enhanced mode costs $0.55 for every run, however little it copies."""
    assert re.findall(r'task_mode\s*=\s*"(\w+)"', (TERRAFORM / "datasync.tf").read_text()) == [
        "BASIC"
    ]


def test_partners_may_only_delete_unfinished_files():
    text = (TERRAFORM / "access.tf").read_text()
    partner = text[text.index('"partner" {') : text.index('"aws_iam_policy_document" "log"')]
    statements = [part for part in partner.split("statement {") if "s3:DeleteObject" in part]
    assert len(statements) == 1 and '/*.part"]' in statements[0]
