"""The product video and public player stay synchronized with their source timeline."""

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "media" / "demo"


def test_product_film_has_all_current_shots_and_exact_chapter_timing():
    """Preserve the complete 0.16.3 product composition linked from the archive."""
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
    french = json.loads((DEMO / "src/product-captions-fr.json").read_text())
    assert set(french) == ids
    assert "kogarasu-0.16.3-product-film.mp4" in (DEMO / "product-player.html").read_text(
        encoding="utf-8"
    )


def test_current_player_and_both_caption_tracks_match_the_renderer(tmp_path, monkeypatch):
    from media.demo.scripts import render_019

    monkeypatch.setattr(render_019, "DEMO", tmp_path)
    monkeypatch.setattr(render_019, "OUT", tmp_path)
    render_019.tracks()
    player = (DEMO / "product-player.html").read_text(encoding="utf-8")
    starts = [scene[0] for scene in render_019.SCENES]
    assert starts == [0, 5, 10, 15, 20, 26, 31, 35, 40, 45, 51, 55]
    assert [int(x) for x in re.findall(r'data-time="(\d+)"', player)] == starts
    assert (DEMO / "public/019-score.m4a").stat().st_size > 1_000_000
    chapter_data = (tmp_path / "019.ffmetadata").read_text(encoding="utf-8")
    assert re.findall(r"^END=(\d+)$", chapter_data, re.M) == [
        str(stop * 1000) for stop in starts[1:] + [60]
    ]
    for language in ("en", "fr"):
        name = f"product-film.{language}.vtt"
        vtt = (DEMO / name).read_text(encoding="utf-8")
        assert vtt == (tmp_path / name).read_text(encoding="utf-8")
        assert vtt.startswith("WEBVTT\n") and vtt.count(" --> ") == len(starts)
        assert "00:00:59.950" in vtt
        assert re.search(
            rf'<track [^>]*src="{re.escape(name)}(?:\?[^"]*)?"[^>]*srclang="{language}"', player
        )


def test_archived_films_are_preserved_and_live_roadmaps_agree():
    readme = (ROOT / "README.md").read_text()
    player = (DEMO / "product-player.html").read_text()
    for name in (
        "v0.16.1/kogarasu-demo.mp4",
        "v0.16.1/kogarasu-walkthrough.mp4",
        "v0.16.2/kogarasu-0.16.2-walkthrough.mp4",
    ):
        assert name not in readme and name in player
    assert "## Explore Kogarasu — the product film" not in readme
    assert "https://23r0534zxt.github.io/kogarasu/demo/" in readme
    readme_roadmap = readme.split("## Roadmap", 1)[1].split("## Repository", 1)[0]
    site_roadmap = (ROOT / "docs/site/index.html").read_text().split('id="roadmap"', 1)[1]
    roadmap = (DEMO / "src/Roadmap.tsx").read_text()
    for source in (readme_roadmap, site_roadmap, roadmap):
        assert "VolWeb" not in source
        assert source.index("Kogarasu Server") < source.index("AI analyst assistant")
    assert (ROOT / "docs/assets/host/kogarasu-product-cover.webp").is_file()
    assert (ROOT / "docs/assets/host/kogarasu-product-player.webp").is_file()


def test_product_player_uses_local_media_and_downloads_it():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    import pytest

    playwright = pytest.importorskip("playwright.sync_api")
    content = (DEMO / "product-player.html").read_text(encoding="utf-8")
    payload = b"example video bytes"

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/subfolder/demo/":
                mime, body = "text/html", content.encode()
            elif self.path.startswith("/subfolder/demo/kogarasu-0.19.0-product-film.mp4"):
                mime, body = "video/mp4", payload
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{server.server_port}/subfolder/demo/"
        try:
            with playwright.sync_playwright() as pw:
                browser = pw.chromium.launch(
                    executable_path=os.environ.get("FIREBLADE_CHROMIUM") or None
                )
                try:
                    page = browser.new_page(accept_downloads=True)
                    page.route(
                        "**/*",
                        lambda route: route.continue_()
                        if route.request.url.startswith(origin)
                        else route.abort(),
                    )
                    page.goto(origin, wait_until="domcontentloaded")
                    source = page.locator("#film").evaluate("el => el.src")
                    link = page.get_by_role("link", name="Download MP4")
                    assert source.startswith(origin + "kogarasu-0.19.0-product-film.mp4")
                    assert link.evaluate("el => el.href") == source
                    with page.expect_download() as event:
                        link.click()
                    assert event.value.suggested_filename == "kogarasu-0.19.0-product-film.mp4"
                    assert Path(event.value.path()).read_bytes() == payload
                finally:
                    browser.close()
        finally:
            server.shutdown()
            thread.join()


def test_chapter_selection_keeps_only_latest_pending_seek_and_reports_error():
    import pytest

    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("FIREBLADE_CHROMIUM") or None)
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content((DEMO / "product-player.html").read_text(encoding="utf-8"))
            # Drive the media element's asynchronous boundary independently of codec support.
            page.evaluate("""() => {
                const media = document.querySelector('#film');
                window.mediaTest = {ready: 0, time: 0, loads: 0, seeks: []};
                Object.defineProperties(media, {
                    readyState: {get: () => mediaTest.ready},
                    currentTime: {
                        get: () => mediaTest.time,
                        set: value => {mediaTest.seeks.push(value); mediaTest.time=value;}
                    }
                });
                media.load = () => {mediaTest.loads++;};
            }""")
            page.locator('[data-time="20"]').click()
            page.locator('[data-time="35"]').click()
            page.evaluate("""() => {
                mediaTest.ready=1;
                document.querySelector('#film').dispatchEvent(new Event('loadedmetadata'));
            }""")
            assert page.evaluate("mediaTest.seeks") == [35]
            assert page.evaluate("mediaTest.loads") == 1
            assert page.locator('[data-time="35"]').get_attribute("aria-current") == "true"
            page.evaluate("mediaTest.ready=0")
            page.locator('[data-time="51"]').click()
            page.locator("#film").evaluate("el => el.dispatchEvent(new Event('error'))")
            assert "unable" in page.locator("#chapter-status").inner_text().lower()
        finally:
            browser.close()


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


def test_sparse_frame_plan_includes_real_motion_and_cut_boundaries():
    import pytest

    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required to check the rendering plan")
    script = """
import assert from 'node:assert/strict';
import {changingFrames} from './media/demo/scripts/product-frame-plan.mjs';
assert.deepEqual(changingFrames({id:'motion', seconds:8, motion:'clip.mp4'}),
  [0, ...Array.from({length:55}, (_, i) => 72+i), 191]);
assert.deepEqual(changingFrames({id:'still', seconds:8, after:'next.webp'}), [0,93,191]);
assert.deepEqual(changingFrames({id:'montage', kind:'montage', seconds:8}), [0,64,128,191]);
assert.equal(changingFrames({id:'opening', kind:'intro', seconds:8})[60], 60);
assert.throws(() => changingFrames({id:'bad', seconds:1, motion:'clip.mp4'}), /Invalid motion/);
"""
    subprocess.run([node, "--input-type=module", "-e", script], cwd=ROOT, check=True, timeout=30)


def test_guide_renderer_passes_real_os_path_to_bundler(tmp_path):
    """Exercise the script's entrypoint contract without a heavy Remotion render."""
    import pytest

    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required to check the guide renderer")
    checkout = tmp_path / "Kogarasu Review é"
    (checkout / "scripts").mkdir(parents=True)
    (checkout / "src").mkdir()
    shutil.copyfile(
        DEMO / "scripts/render-guide-stills.mjs", checkout / "scripts/render-guide-stills.mjs"
    )
    (checkout / "src/index.tsx").write_text("// fixture entrypoint")
    shutil.copyfile(DEMO / "src/timing.json", checkout / "src/timing.json")
    for name, source in {
        "bundler": """
import {accessSync} from 'node:fs';
export async function bundle({entryPoint}) { accessSync(entryPoint); return entryPoint; }
""",
        "renderer": """
import {writeFileSync} from 'node:fs';
export async function openBrowser() { return {close: async () => {}}; }
export async function selectComposition() { return {fps:10, durationInFrames:173}; }
export async function renderStill({output, frame}) { writeFileSync(output, String(frame)); }
""",
    }.items():
        folder = checkout / "node_modules" / "@remotion" / name
        folder.mkdir(parents=True)
        (folder / "package.json").write_text('{"type":"module","exports":"./index.mjs"}')
        (folder / "index.mjs").write_text(source)
    output = checkout / "out"
    subprocess.run(
        [node, "scripts/render-guide-stills.mjs", str(output), "1"],
        cwd=checkout,
        check=True,
        timeout=30,
    )
    assert (output / "guide-00.jpg").read_text() == "43"
    assert (output / "guide-01.jpg").read_text() == "129"
