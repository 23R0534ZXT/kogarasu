# GitHub Pages presentation

Run the exporter from the repository root with Python 3.11 or later. It uses only
the standard library. Choose a staging directory or an existing Pages checkout.

```sh
pages=/path/to/gh-pages
python -m scripts.presentation.site "$pages"
```

The exporter writes `index.html`, `features.json`, `demo.csv` and `site-assets/`.
It copies the synthetic sample from `examples/demo.csv` unchanged. The site
and player both link to this file. Existing files in `demo/` are preserved.

## Publish the film

After [rendering the product film](../../media/demo/README.md), stage the
player, both caption tracks and the matching MP4 together.

```sh
mkdir -p "$pages/demo"
cp media/demo/product-player.html "$pages/demo/index.html"
cp media/demo/product-film.en.vtt media/demo/product-film.fr.vtt \
  media/demo/out/kogarasu-0.19.0-product-film.mp4 "$pages/demo/"
python -m http.server 8000 --bind 127.0.0.1 --directory "$pages"
```

Open <http://127.0.0.1:8000/>. Check the five gallery images, play the film,
switch between English and French captions and download the sample. In Host,
import the 80 records and search for `Interactive logon` to see 20 matches.

## Sources

- The feature directory on the site and in Help uses
  `src/fireblade/web/feature_catalog.py`. It reads shipped menus, workspace
  controls, dialogs and built-in profiles. Edit
  `src/fireblade/web/static/feature-guide.json` for alternative names and
  navigation guidance. Local cases and installed plug-ins stay private.
- The five lossless WebP screenshots in `screenshots/` show Host 0.19.0 running
  locally in Chromium with synthetic data. Timeline and Analyses show
  `examples/demo.csv` in the one-grid-per-file layout. Process lineage uses the
  inventory fixture from `tests/web/test_browser_process_lineage.py`. My graphs
  shows the Network topology template. Report studio shows a simulated access
  review with two confirmed observations.
- The cover and player poster come from `docs/assets/host/kogarasu-product-cover.webp`
  and `kogarasu-product-player.webp`. Fonts and their licenses ship in `site-assets/`.
