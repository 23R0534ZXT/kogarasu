# Kogarasu Host product demo

The Remotion project renders a 62-second video at 1920 × 1080 and 30 fps. The
screen captures in `public/` show a synthetic Northwind investigation in Kogarasu
Host 0.16.0. The soundtrack is an original instrumental synthesized by
`score.py`. The Japanese title uses a three-character subset of Noto Serif JP.
Its SIL Open Font License is included alongside the font.

With Node.js 22 or later, install dependencies and open Remotion Studio.

```bash
npm ci
npm run studio
```

Render the MP4 and the README cover from this directory.

```bash
npm run render
npx remotion still src/index.tsx KogarasuPoster out/cover.png
ffmpeg -i out/cover.png -vf scale=1200:-1 -c:v libwebp -quality 89 ../../docs/assets/host/kogarasu-video-cover.webp
```

To regenerate the audio, run `python score.py` with NumPy, SciPy and FFmpeg
with libmp3lame installed.
