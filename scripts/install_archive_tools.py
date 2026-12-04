"""Install pinned upstream archive commands for the Linux Host.

Executables are separate processes, not linked into Kogarasu. Downloads are
verified against release digests and only named regular members are copied.
"""

import argparse
import hashlib
import shutil
import tarfile
import tempfile
import urllib.request
from pathlib import Path

TOOLS = (
    (
        "https://github.com/ip7z/7zip/releases/download/26.06/7z2606-linux-x64.tar.xz",
        "2b539cf067b2ad48e1baa5093dbaa8818b73542d1222a0ffde9dc5f2922ea62e",
        {"7zz": "7zz", "License.txt": "7zip-LICENSE.txt", "readme.txt": "7zip-README.txt"},
    ),
    (
        "https://github.com/FiloSottile/age/releases/download/v1.4.0/age-v1.4.0-linux-amd64.tar.gz",
        "63d2f666efd5456eff86c956449ecb322f2b6eb6c5a5af4714ebb318650867cd",
        {
            "age/age": "age",
            "age/age-keygen": "age-keygen",
            "age/age-plugin-batchpass": "age-plugin-batchpass",
            "age/LICENSE": "age-LICENSE.txt",
        },
    ),
)


SOURCE_URL = "https://github.com/ip7z/7zip/releases/download/26.06/7z2606-src.tar.xz"
SOURCE_SHA256 = "a4e374c8f864f51df48c2cfd0e1413ec3b2ea030deae852d6a655402ebb61ac4"


def install(destination: Path):
    destination.mkdir(parents=True, exist_ok=True)
    for url, expected, members in TOOLS:
        with tempfile.TemporaryFile() as downloaded:
            digest = hashlib.sha256()
            with urllib.request.urlopen(url, timeout=120) as response:
                while block := response.read(1024 * 1024):
                    digest.update(block)
                    downloaded.write(block)
            if digest.hexdigest() != expected:
                raise ValueError(f"Archive-tool checksum mismatch: {url}")
            downloaded.seek(0)
            with tarfile.open(fileobj=downloaded, mode="r:*") as archive:
                for member, name in members.items():
                    info = archive.getmember(member)
                    if not info.isfile() or info.size > 64 * 1024**2:
                        raise ValueError(f"Invalid upstream archive-tool member: {member}")
                    target = destination / name
                    with archive.extractfile(info) as source, target.open("wb") as output:
                        shutil.copyfileobj(source, output)
                    target.chmod(
                        0o755
                        if name in ("7zz", "age", "age-keygen", "age-plugin-batchpass")
                        else 0o644
                    )

    # The LGPL decoder is distributed as a separate executable with matching
    # source, not merely the licence notice. Leave upstream source intact.
    with tempfile.TemporaryFile() as downloaded:
        digest = hashlib.sha256()
        with urllib.request.urlopen(SOURCE_URL, timeout=120) as response:
            while block := response.read(1024 * 1024):
                digest.update(block)
                downloaded.write(block)
        if digest.hexdigest() != SOURCE_SHA256:
            raise ValueError("7-Zip source checksum mismatch")
        downloaded.seek(0)
        with (destination / "7zip-source.tar.xz").open("wb") as output:
            shutil.copyfileobj(downloaded, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", type=Path, required=True)
    install(parser.parse_args().dest)
