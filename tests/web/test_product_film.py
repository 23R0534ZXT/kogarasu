"""The product video and public player stay synchronized with their source timeline."""

import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "media" / "demo"


def test_product_film_has_all_current_shots_and_exact_chapter_timing():
    chapters = json.loads((DEMO / "src/product-film.json").read_text())
    starts = []
    total = 0
    ids = set()
    assets = DEMO / "public/product"
    for chapter in chapters:
        starts.append(total)
        for shot in chapter["shots"]:
            assert shot["id"] not in ids
            ids.add(shot["id"])
            assert shot["seconds"] > 0 and shot["caption"]
            for field in ("file", "after", "motion"):
                if field in shot:
                    assert (assets / shot[field]).is_file(), shot[field]
            if "motion" in shot:
                assert shot["motionStart"] + shot["motionSeconds"] <= shot["seconds"]
            total += shot["seconds"]
    assert starts == [0, 20, 60, 100, 140, 190, 230]
    assert total == 260
    assert {"source-clock", "graph-library", "report-editor", "roadmap", "feature-search"} <= ids
    assert (assets / "product-score.mp3").stat().st_size > 1_000_000
    player = (DEMO / "product-player.html").read_text()
    assert [int(x) for x in re.findall(r'data-time="(\d+)"', player)] == starts
    vtt = (DEMO / "product-film.en.vtt").read_text()
    assert vtt.startswith("WEBVTT\n") and vtt.count(" --> ") == len(ids)
    assert "00:04:20.000" in vtt
    french = json.loads((DEMO / "src/product-captions-fr.json").read_text())
    french_vtt = (DEMO / "product-film.fr.vtt").read_text()
    assert set(french) == ids
    assert re.findall(r"^.* --> .*$", vtt, flags=re.M) == re.findall(
        r"^.* --> .*$", french_vtt, flags=re.M
    )
    assert 'srclang="fr"' in player and 'srclang="en"' in player


def test_archived_films_and_planned_memory_analysis_are_preserved():
    readme = (ROOT / "README.md").read_text()
    player = (DEMO / "product-player.html").read_text()
    for name in (
        "v0.16.1/kogarasu-demo.mp4",
        "v0.16.1/kogarasu-walkthrough.mp4",
        "v0.16.2/kogarasu-0.16.2-walkthrough.mp4",
        "https://23r0534zxt.github.io/kogarasu/demo/kogarasu-0.16.3-product-film.mp4",
    ):
        assert name not in readme and name in player
    assert "## Explore Kogarasu — the product film" not in readme
    assert "https://23r0534zxt.github.io/kogarasu/demo/" in readme
    for source in (readme.split("## Roadmap", 1)[1], (ROOT / "docs/site/index.html").read_text()):
        assert source.index("VolWeb") < source.index("AI analyst assistant")
    roadmap = (DEMO / "src/Roadmap.tsx").read_text()
    assert roadmap.index("VolWeb") < roadmap.index("AI analyst assistant")
    assert (ROOT / "docs/assets/host/kogarasu-product-cover.webp").is_file()
    assert (ROOT / "docs/assets/host/kogarasu-product-player.webp").is_file()


def test_product_capture_manifest_matches_the_committed_media():
    folder = DEMO / "public/product"
    manifest = json.loads((folder / "capture-manifest.json").read_text())
    assert manifest["release"] == "0.16.3"
    names = set()
    for asset in manifest["assets"]:
        assert asset["asset"] not in names
        names.add(asset["asset"])
        assert hashlib.sha256((folder / asset["asset"]).read_bytes()).hexdigest() == asset["sha256"]
    assert names == {p.name for p in folder.iterdir() if p.name != "capture-manifest.json"}


def test_product_interface_is_full_frame_in_a_fixed_right_panel():
    source = (DEMO / "src/ProductFilm.tsx").read_text().split("export function ProductPoster", 1)[0]
    assert "objectFit:'cover'" not in source
    assert "scale:zoom" not in source
    assert "transformOrigin:origin" not in source
    assert "function SplitScene(" in source
    assert "<SplitScene" in source
