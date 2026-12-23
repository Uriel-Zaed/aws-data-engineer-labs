"""Helpers that let a demo prove its claims instead of only printing them."""

import json
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from botocore.exceptions import ClientError


def expect(condition: bool, claim: str) -> None:
    """Print the claim if it holds, otherwise stop the demo."""
    if not condition:
        raise SystemExit(f"FAILED: {claim}")
    print(f"ok: {claim}")


def error_code(action: Callable[[], object]) -> str | None:
    """Run an AWS call and return its error code, or None if it succeeded."""
    try:
        action()
    except ClientError as error:
        return error.response["Error"]["Code"]
    return None


def wait_until[T](
    probe: Callable[[], T], what: str, timeout: float = 120, interval: float = 3
) -> T:
    """Repeat a probe until it returns something truthy. Many AWS changes take time to spread."""
    deadline = time.monotonic() + timeout
    while True:
        result = probe()
        if result:
            return result
        if time.monotonic() >= deadline:
            raise SystemExit(f"FAILED: gave up after {timeout:.0f}s waiting for {what}")
        time.sleep(interval)


def terraform_outputs(project: Path) -> dict[str, str]:
    """Read the outputs of a deployed project."""
    raw = subprocess.run(
        ["terraform", f"-chdir={project / 'terraform'}", "output", "-json"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    outputs = {name: item["value"] for name, item in json.loads(raw).items()}
    if not outputs:
        raise SystemExit(f"{project.name} is not deployed; run: make up P={project.name[:2]}")
    return outputs
