"""Read-only acquisition using the published recovery password of a synthetic volume."""

import hashlib
import os
import shutil
from pathlib import Path

import pytest
from dissect.target import container

from fireblade.core.collection import ToolPack
from fireblade.core.disk import DiskCollection
from fireblade.core.disk_browser import browse, image_entry, open_image
from tests.core.test_disk import LOG, fat_image, two_partition_image

FIXTURE = Path(__file__).parents[1] / "fixtures/disks/bitlocker-fat.E01"
RECOVERY_PASSWORD = "284867-596541-514998-422114-660297-261613-215424-199408"
WRONG_PASSWORD = "-".join(["000000"] * 8)
IMAGE_HASH = "760f93323efefcdbb256668ee49551b51149431866a9d9cd48b940d6855e6b6c"


def encrypted_image(path):
    with FIXTURE.open("rb") as handle, container.open(handle) as source, path.open("xb") as target:
        shutil.copyfileobj(source, target)
    return path


def test_encrypted_partition_uses_only_the_supplied_recovery_password(tmp_path, caplog):
    image = encrypted_image(tmp_path / "volume.img")
    for secret in ("", "malformed-key", WRONG_PASSWORD):
        with pytest.raises(ValueError, match="BitLocker") as failure:
            browse(image, recovery_key=secret)
        assert not secret or secret not in str(failure.value)
    with open_image(image, recovery_key=RECOVERY_PASSWORD) as volume:
        assert image_entry(volume, 1, "/VAR/LOG/AUTH.LOG").read_bytes() == LOG
    assert RECOVERY_PASSWORD not in caplog.text and WRONG_PASSWORD not in caplog.text
    with image.open("rb") as source:
        assert hashlib.file_digest(source, "sha256").hexdigest() == IMAGE_HASH


def test_mixed_disk_keeps_clear_filesystems_available_and_locked_partition_distinct(tmp_path):
    clear = fat_image(tmp_path / "clear.img").read_bytes()
    encrypted = encrypted_image(tmp_path / "locked.img").read_bytes()
    image = two_partition_image(tmp_path / "mixed.raw", (clear, encrypted))
    partitions = browse(image)["partitions"]
    assert partitions[0] == {"index": 1, "type": "fat"}
    assert partitions[1]["locked"] and partitions[1]["bitlocker"]
    assert browse(image, 1, "/VAR/LOG")["entries"][0]["name"] == "AUTH.LOG"
    with pytest.raises(ValueError, match="BitLocker"):
        browse(image, 2, "/")
    opened = browse(image, 2, "/VAR/LOG", recovery_key=RECOVERY_PASSWORD)
    assert opened["entries"][0]["size"] == len(LOG)
    assert opened["partitions"][1] == {"index": 2, "type": "fat", "bitlocker": True}


@pytest.mark.parametrize("kind", ["image", "physical"])
def test_worker_copies_and_hashes_plaintext_without_changing_ciphertext(tmp_path, kind):
    if kind == "physical" and os.name == "nt":
        pytest.skip("Device length on Windows requires a hardware handle.")
    image = encrypted_image(tmp_path / "evidence.img")
    work = tmp_path / "case"
    collection = DiskCollection(
        image, work, ToolPack(tmp_path / "tools"), source_kind=kind, recovery_key=RECOVERY_PASSWORD
    )
    report = collection.parse()
    [captured] = report["disk"]["artifacts"]
    assert captured["relative"] == "VAR/LOG/AUTH.LOG"
    assert Path(captured["extracted"]).read_bytes() == LOG
    assert captured["sha256"] == hashlib.sha256(LOG).hexdigest()
    assert report["documents"]
    assert RECOVERY_PASSWORD not in str(report)
    for path in work.rglob("*.json"):
        assert RECOVERY_PASSWORD not in path.read_text()
    with image.open("rb") as source:
        assert hashlib.file_digest(source, "sha256").hexdigest() == IMAGE_HASH


def test_encrypted_ewf_reports_logical_capacity_before_requesting_the_key():
    from fireblade.web.service import Library

    assert Library._estimate_image(FIXTURE) == (51032064, "image-logical")
    listing = browse(FIXTURE, 1, "/VAR/LOG", recovery_key=RECOVERY_PASSWORD)
    assert listing["entries"][0]["name"] == "AUTH.LOG"
