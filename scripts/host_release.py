"""Validate the Host's tag against the checked-out project before publication."""

import re
import sys
import tomllib
from pathlib import Path

NUMBER = r"(?:0|[1-9][0-9]*)"
# SemVer permits leading zeroes only in prerelease identifiers containing a letter or hyphen.
IDENTIFIER = rf"(?:{NUMBER}|[0-9]*[A-Za-z-][A-Za-z0-9-]*)"
TAG = re.compile(
    rf"v{NUMBER}\.{NUMBER}\.{NUMBER}(?:-(?P<prerelease>{IDENTIFIER}(?:\.{IDENTIFIER})*))?"
)


def main():
    with Path("pyproject.toml").open("rb") as source:
        version = tomllib.load(source)["project"]["version"]
    tag = sys.argv[1]
    revision = re.fullmatch(
        r"container/v(" + NUMBER + r"\." + NUMBER + r"\." + NUMBER + r")-r([1-9][0-9]*)", tag
    )
    if revision and "--container" in sys.argv[2:]:
        if revision[1] != version or len(tag.removeprefix("container/v")) > 128:
            raise SystemExit(
                "The container revision tag must match the checked-out stable version."
            )
        print(f"revision={revision[1]}-r{revision[2]}")
        print("stable=false")
        return
    match = TAG.fullmatch(tag)
    if not match or tag != f"v{version}" or len(tag) - 1 > 128:
        raise SystemExit(
            "The release tag must match the project's version and form a valid image tag."
        )
    print("stable=false" if match["prerelease"] else "stable=true")


if __name__ == "__main__":
    main()
