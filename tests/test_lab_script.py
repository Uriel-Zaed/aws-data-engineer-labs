"""Check the deploy/destroy script with fake aws and terraform commands."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
FAKE_AWS = """#!/usr/bin/env bash
[[ "$*" == *Arn* ]] && echo "${FAKE_ARN}" || echo 123456789012
"""
FAKE_TERRAFORM = """#!/usr/bin/env bash
echo "$2" >> "$CALLS"
[[ "$2" != "${FAIL_ON:-none}" ]]
"""


@pytest.fixture
def lab(tmp_path):
    """Run lab.sh in a throwaway repo that has one project, number 99."""
    project = tmp_path / "projects" / "99-fake"
    (project / "terraform").mkdir(parents=True)
    (tmp_path / "projects" / "00-bootstrap" / "terraform").mkdir(parents=True)
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "lab.sh", tmp_path / "scripts")
    fake_bin, venv_bin = tmp_path / "bin", tmp_path / ".venv" / "bin"
    fake_bin.mkdir()
    venv_bin.mkdir(parents=True)
    (project / "demo.py").touch()
    for path, body in {
        fake_bin / "aws": FAKE_AWS,
        fake_bin / "terraform": FAKE_TERRAFORM,
        venv_bin / "python": '#!/usr/bin/env bash\nexit "${DEMO_EXIT:-0}"\n',
    }.items():
        path.write_text(body)
        path.chmod(0o755)
    calls = tmp_path / "calls"

    def run(action, number="99", **env):
        calls.write_text("")
        result = subprocess.run(
            [tmp_path / "scripts" / "lab.sh", action, number],
            env={
                "PATH": f"{fake_bin}:{os.environ['PATH']}",
                "HOME": str(tmp_path),
                "CALLS": str(calls),
                "FAKE_ARN": "arn:aws:iam::123456789012:user/lab",
                **env,
            },
            capture_output=True,
            text=True,
            timeout=30,
        )
        return result, calls.read_text().split()

    return run


def test_demo_deploys_then_destroys(lab):
    result, calls = lab("demo")
    assert result.returncode == 0, result.stderr
    assert calls == ["init", "apply", "init", "destroy"]


def test_demo_destroys_and_still_fails_when_the_demo_fails(lab):
    result, calls = lab("demo", DEMO_EXIT="3")
    assert result.returncode != 0
    assert calls[-1] == "destroy"


def test_demo_destroys_after_a_half_finished_apply(lab):
    result, calls = lab("demo", FAIL_ON="apply")
    assert result.returncode != 0
    assert calls[-1] == "destroy"


def test_a_failed_destroy_is_reported_loudly(lab):
    result, _ = lab("demo", FAIL_ON="destroy")
    assert result.returncode != 0
    assert "DESTROY FAILED" in result.stderr


def test_plan_never_deploys(lab):
    result, calls = lab("plan")
    assert result.returncode == 0, result.stderr
    assert calls == ["init", "plan"]


def test_root_user_is_refused(lab):
    result, calls = lab("up", FAKE_ARN="arn:aws:iam::123456789012:root")
    assert result.returncode != 0
    assert "root user" in result.stderr
    assert calls == []


def test_bootstrap_cannot_be_destroyed_by_accident(lab):
    for action in ["down", "demo"]:
        result, calls = lab(action, "00")
        assert result.returncode != 0
        assert calls == []


@pytest.mark.parametrize("number", ["", "4", "../x", "42"])
def test_unknown_project_is_refused(lab, number):
    result, calls = lab("up", number)
    assert result.returncode != 0
    assert calls == []


@pytest.mark.parametrize("action", ["up", "down"])
def test_deployments_do_not_run_the_shared_provider(lab, tmp_path, action):
    shared = tmp_path / "cache" / "arm64"
    shared.mkdir(parents=True)
    (shared / "provider").write_text("original")
    providers = tmp_path / "projects" / "99-fake" / "terraform" / ".terraform" / "providers"
    providers.mkdir(parents=True)
    (providers / "arm64").symlink_to(shared)

    result, _ = lab(action)

    assert result.returncode == 0, result.stderr
    (shared / "provider").write_text("rewritten by another init")
    assert not (providers / "arm64").is_symlink()
    assert (providers / "arm64" / "provider").read_text() == "original"
