# GitHub Pages presentation

From a checkout, export the public page with Python 3.11 or later.

```sh
python -m scripts.presentation.site /path/to/gh-pages
```

The exporter writes `index.html`, `features.json` and `site-assets/`. Keep the published walkthrough in `demo/` alongside them. All site assets and fonts load from the project directory.

The feature directory in Help and on GitHub Pages uses `src/fireblade/web/feature_catalog.py`. It reads the shipped Host menus, workspace controls, dialogs and built-in profile names. Edit `src/fireblade/web/static/feature-guide.json` for alternative names, contextual capabilities and navigation guidance. Local case contents and installed plugins are private to the workstation.

The exporter uses the container walkthrough images in `media/demo/public/walkthrough/` and the README’s My graphs and Report studio captures in `docs/assets/host/`. Font licenses ship alongside the fonts in `site-assets/`.

The product film cover and player poster are exported from `docs/assets/host/kogarasu-product-cover.webp` and `kogarasu-product-player.webp`. To publish the current film, copy `media/demo/product-player.html` to `demo/index.html` and both `media/demo/product-film.{en,fr}.vtt` tracks and the rendered `media/demo/out/kogarasu-0.16.3-product-film.mp4` to `demo/`; the exporter deliberately preserves the deployed player and archived media.
