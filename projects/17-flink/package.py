"""Build build/app.zip: main.py and the connector that lets Flink talk to Kinesis.

AWS runs Flink, but without connectors. scripts/lab.sh calls this before a plan or a deployment.
"""

import hashlib
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).parent
BUILD = HERE / "build"
JAR = BUILD / "kinesis.jar"
NAME = "flink-sql-connector-aws-kinesis-streams"
VERSION = "6.1.0-2.2"  # the part behind the dash is the Flink version
URL = f"https://repo1.maven.org/maven2/org/apache/flink/{NAME}/{VERSION}/{NAME}-{VERSION}.jar"
SHA256 = "204d13acc347dd70a385d2b0e384d7a2cdb3d7731ce31bfea5bd5f9b7466e515"


def verified(content: bytes) -> bytes:
    if hashlib.sha256(content).hexdigest() != SHA256:
        raise SystemExit(f"{URL} is not the file this project was tested with")
    return content


def package() -> Path:
    BUILD.mkdir(exist_ok=True)
    if not JAR.exists():
        with urllib.request.urlopen(URL, timeout=120) as reply:
            JAR.write_bytes(verified(reply.read()))
    target = BUILD / "app.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(HERE / "app" / "main.py", "main.py")
        archive.writestr("lib/kinesis.jar", verified(JAR.read_bytes()))
    return target


if __name__ == "__main__":
    path = package()
    print(f"packaged {path.name}: {path.stat().st_size / 1e6:.0f} MB")
