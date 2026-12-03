"""Export the buildless GitHub Pages presentation while preserving the existing demo/."""

import argparse
import json
import sys
from pathlib import Path
from shutil import copyfile

ROOT = Path(__file__).resolve().parents[2]
# The exporter works in a clean checkout with just the Python standard library.
sys.path.insert(0, str(ROOT / "src"))
from fireblade.web.feature_catalog import STATIC, catalogue  # noqa: E402

SITE = ROOT / "docs" / "site"
SCREENSHOTS = ROOT / "media" / "demo" / "public" / "walkthrough"


def export(destination: Path):
    assets = destination / "site-assets"
    assets.mkdir(parents=True, exist_ok=True)
    copyfile(SITE / "index.html", destination / "index.html")
    for folder, files in (
        (SITE, ("site.css", "site.js")),
        (STATIC, ("feature-directory.css", "feature-directory.js", "kogarasu-mark.png")),
    ):
        for filename in files:
            copyfile(folder / filename, assets / filename)
    for font in sorted((SITE / "fonts").iterdir()):
        copyfile(font, assets / font.name)
    for source, output in (
        ("timeline.webp", "timeline.webp"),
        ("lineage.webp", "lineage.webp"),
        ("bookmark-before.webp", "analyses.webp"),
    ):
        copyfile(SCREENSHOTS / source, assets / output)
    for name in ("my-graphs-network.webp", "report-studio.webp"):
        copyfile(ROOT / "docs" / "assets" / "host" / name, assets / name)
    copyfile(
        ROOT / "docs" / "assets" / "host" / "kogarasu-product-cover.webp",
        assets / "product-cover.webp",
    )
    copyfile(
        ROOT / "docs" / "assets" / "host" / "kogarasu-product-player.webp",
        assets / "product-player.webp",
    )
    data = catalogue()
    (destination / "features.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return len(data["features"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "destination",
        type=Path,
        help="directory to receive index.html, features.json and site-assets/",
    )
    destination = parser.parse_args().destination
    count = export(destination)
    print(f"Exported {count} features to {destination}")


if __name__ == "__main__":
    main()
