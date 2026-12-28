"""A small calculation that keeps one processor busy, to compare memory sizes and hit a timeout."""

import hashlib
import time

runs = 0  # lives as long as the environment, so a second run in it sees 1


def handler(event: dict, _context: object) -> dict:
    global runs
    runs += 1
    started, digest = time.perf_counter(), b""
    for _ in range(event["rounds"]):
        digest = hashlib.sha256(digest).digest()
    return {
        "digest": digest.hex(),
        "seconds": round(time.perf_counter() - started, 3),
        "warm": runs > 1,
    }
