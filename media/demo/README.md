# Kogarasu Host product demo

The Remotion project renders an 11-minute, 45-second walkthrough at 1920 × 1080 and 30 fps. The
screen captures in `public/` show a synthetic Northwind investigation in Kogarasu
Host 0.16.1. The Hayabusa scene uses the public DeepBlueCLI training log pinned in
the repository's [forensic toolchain manifest](../../config/forensic-toolchain.json).
The soundtrack is an original instrumental synthesized by
`score.py` and `guide_score.py`. The Japanese title uses a three-character subset of Noto Serif JP.
Its SIL Open Font License is included alongside the font.

With Node.js 22 or later, install dependencies and open Remotion Studio.

```bash
npm ci
npm run studio
```

Render the MP4, README cover and roadmap artwork from this directory.

```bash
npm run render
npx remotion still src/index.tsx KogarasuPoster out/cover.png
ffmpeg -i out/cover.png -vf scale=1200:-1 -c:v libwebp -quality 89 ../../docs/assets/host/kogarasu-video-cover.webp
npx remotion still src/index.tsx KogarasuRoadmap out/roadmap.png
ffmpeg -i out/roadmap.png -vf scale=1200:-1 -c:v libwebp -quality 89 ../../docs/assets/host/kogarasu-roadmap.webp
```

The published MP4 includes chapter markers. Copy them into a render without
re-encoding the video or audio.

```bash
ffmpeg -i out/kogarasu-demo.mp4 -i chapters.ffmetadata -map 0 -map_chapters 1 -c copy -movflags +faststart out/kogarasu-demo-with-chapters.mp4
```

Run `python guide_score.py` to regenerate the walkthrough soundtrack. Run
`python score.py` for the shorter introductory score. Both use NumPy, SciPy
and FFmpeg with libmp3lame.
