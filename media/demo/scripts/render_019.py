"""Compose the 60-second Host 0.19 film and website covers from the scripted GUI run."""

import math
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

DEMO = Path(__file__).resolve().parents[1]
ROOT = DEMO.parents[1]
OUT = DEMO / "out"
SHOTS = OUT / "019"
FONT = ROOT / "docs/site/fonts"
SIZE = 1920, 1080
CREAM = "#f9f2df"
RED = "#ff8065"
MUTED = "#cec2b5"
FPS = 24


@lru_cache
def face(size, style="body"):
    family = {
        "bold": "barlow-condensed-latin-700-normal",
        "body": "instrument-sans-latin-600-normal",
        "light": "instrument-sans-latin-400-normal",
    }[style]
    return ImageFont.truetype(FONT / f"{family}.woff2", size)


def label(draw, xy, s, size, style="body", color=CREAM, anchor="lt"):
    draw.text(xy, s, fill=color, font=face(size, style), anchor=anchor)


@lru_cache
def base():
    bg = Image.new("RGB", SIZE, "#171818")
    d = ImageDraw.Draw(bg)
    for k in range(1600, 0, -4):
        t = (1 - k / 1600) ** 2
        d.ellipse(
            (1540 - k, 345 - k, 1540 + k, 345 + k),
            fill=(int(23 + 82 * t), int(24 + 27 * t), int(24 + 12 * t)),
        )
    for radius in (374, 438, 532, 648, 800):
        d.ellipse(
            (1480 - radius, 523 - radius, 1480 + radius, 523 + radius), outline="#5e3b30", width=1
        )
    for n in range(180):
        angle = math.radians(n * 2)

        def pt(r, angle=angle):
            return 1480 + math.cos(angle) * r, 523 + math.sin(angle) * r

        d.line((pt(435), pt(411 if n % 5 == 0 else 425)), fill="#ae6955", width=2)
    d.line((92, 142, 1828, 142), fill="#765046")
    mark = Image.open(ROOT / "src/fireblade/web/static/kogarasu-mark.png").convert("RGBA")
    small = mark.resize((76, 76), Image.Resampling.LANCZOS)
    bg.paste(small, (92, 38), small)
    label(d, (192, 61), "KOGARASU", 36)
    label(d, (411, 61), "HOST   /   0.19", 36, color=RED)
    label(d, (1828, 64), "DIGITAL FORENSICS      /      WS-LAB-01", 26, color=MUTED, anchor="rt")
    return bg


def cover(end=False, play=False):
    im = base().copy()
    d = ImageDraw.Draw(im)
    mark = (
        Image.open(ROOT / "src/fireblade/web/static/kogarasu-mark.png")
        .convert("RGBA")
        .resize((575, 575), Image.Resampling.LANCZOS)
    )
    im.paste(mark, (1192, 192), mark)
    panel = (
        Image.open(SHOTS / "timeline.png")
        .convert("RGB")
        .resize((965, 543), Image.Resampling.LANCZOS)
    )
    shadow = Image.new("L", SIZE, 0)
    ImageDraw.Draw(shadow).rectangle((940, 472, 1905, 1015), fill=215)
    im.paste("#060403", (0, 0, *SIZE), shadow.filter(ImageFilter.GaussianBlur(34)))
    im.paste(panel, (925, 450))
    d = ImageDraw.Draw(im)
    label(d, (92, 262), "SYNTHETIC CASE     /     29 OCT 2026", 31, color=RED)
    if end:
        label(d, (84, 355), "TRY THE CASE", 146, "bold")
        label(d, (84, 487), "YOURSELF", 146, "bold")
        label(d, (92, 700), "Open demo.csv in Kogarasu Host.", 41)
        label(d, (92, 790), "github.com/23R0534ZXT/kogarasu", 38, color=RED)
    else:
        label(d, (84, 346), "FROM LOGON", 149, "bold")
        label(d, (84, 492), "TO EVIDENCE", 149, "bold")
        label(d, (92, 699), "Which account signed in at 09:00?", 42)
        if play:
            d.rounded_rectangle((94, 825, 570, 928), radius=8, fill=CREAM)
            d.polygon([(132, 856), (132, 897), (164, 876)], fill="#d54a31")
            label(d, (196, 862), "Watch the film     1:00", 34, color="#181817")
        else:
            label(d, (94, 870), "80 RECORDS     /     ONE MINUTE", 30, color=RED)
    return im


def posters():
    for name in ("cover", "player"):
        im = cover(play=name == "cover")
        im.resize((1440, 810), Image.Resampling.LANCZOS).save(
            ROOT / f"docs/assets/host/kogarasu-product-{name}.webp", quality=94
        )
        im.resize((720, 405)).save(OUT / f"{name}.png")


if __name__ == "__main__" and "--covers" in sys.argv:
    posters()

# Start, frame, chapter heading, crop origin, highlighted rectangle in capture pixels, captions.
SCENES = [
    (
        0,
        "intro",
        "From logon to evidence",
        (0, 0),
        None,
        "Which account signed in to WS-LAB-01 at 09:00?",
        "Quel compte s’est connecté à WS-LAB-01 à 9 h ?",
    ),
    (
        5,
        "case",
        "Start a case for WS-LAB-01",
        (216, 278),
        (818, 424, 1342, 795),
        "Create a Windows case. Keep the display clock on UTC.",
        "Créez un dossier Windows et conservez l’affichage en UTC.",
    ),
    (
        10,
        "preview",
        "Preview the 80 records in demo.csv",
        (216, 525),
        (416, 886, 1741, 1130),
        "Check the timestamps and field names before importing.",
        "Vérifiez les dates et les noms de colonnes avant l’import.",
    ),
    (
        15,
        "grid",
        "Start with all 80 records",
        (0, 0),
        (7, 167, 795, 216),
        "In Analyses, set the search scope to This grid.",
        "Dans Analyses, limitez la recherche à la grille active.",
    ),
    (
        20,
        "search",
        "Search for “Interactive logon”",
        (339, 106),
        (730, 304, 1820, 358),
        "Of 20 matches, the 09:00 row names alice and event 4624.",
        "Sur 20 résultats, la ligne de 9 h indique alice et l’événement 4624.",
    ),
    (
        26,
        "note",
        "Bookmark the row for follow-up",
        (0, 540),
        (8, 1091, 1680, 1149),
        "The log identifies an account. Check who was on shift.",
        "Le journal identifie un compte. Vérifiez qui était de service.",
    ),
    (
        31,
        "bookmark",
        "Return to the source from Bookmarks",
        (430, 275),
        (693, 725, 2142, 853),
        "Open the saved row in its original analysis.",
        "Rouvrez la ligne dans son analyse d’origine.",
    ),
    (
        35,
        "confirm",
        "Confirm the observation",
        (216, 344),
        (783, 708, 985, 779),
        "Record only what the event shows.",
        "Consignez uniquement ce que montre l’événement.",
    ),
    (
        40,
        "timeline",
        "Check the events around 09:00",
        (0, 545),
        (7, 809, 1813, 870),
        "Use the timeline to compare the logon with nearby activity.",
        "Comparez la connexion aux événements voisins dans la chronologie.",
    ),
    (
        45,
        "draft",
        "Cite the source in the report",
        (211, 292),
        (548, 601, 1575, 785),
        "The confirmed observation points back to row 1 of demo.csv.",
        "L’observation confirmée renvoie à la ligne 1 de demo.csv.",
    ),
    (
        51,
        "export",
        "Review the client copy and export HTML",
        (429, 546),
        (1286, 895, 2068, 1031),
        "Check the scope, sources and privacy of the exported report.",
        "Vérifiez le périmètre, les sources et la confidentialité du rapport.",
    ),
    (
        55,
        "outro",
        "Try the case yourself",
        (0, 0),
        None,
        "Download demo.csv and repeat the investigation in Kogarasu Host 0.19.",
        "Téléchargez demo.csv et refaites l’enquête avec Kogarasu Host 0.19.",
    ),
]


def tracks():
    chapters = [";FFMETADATA1", "title=Kogarasu Host 0.19 — From logon to evidence"]
    for lang, column in (("en", 5), ("fr", 6)):
        vtt = ["WEBVTT", ""]
        for n, scene in enumerate(SCENES):
            start = scene[0]
            stop = SCENES[n + 1][0] if n + 1 < len(SCENES) else 60
            position = (
                " line:0"
                if scene[1] in ("preview", "note", "bookmark", "confirm", "export")
                else ""
            )
            vtt += [
                f"00:00:{start:02}.000 --> 00:00:{stop - 1:02}.950{position}",
                scene[column],
                "",
            ]
            if column == 5:
                chapters += [
                    "[CHAPTER]",
                    "TIMEBASE=1/1000",
                    f"START={start * 1000}",
                    f"END={stop * 1000}",
                    f"title={scene[2]}",
                ]
        (DEMO / f"product-film.{lang}.vtt").write_text("\n".join(vtt), encoding="utf-8")
    (OUT / "019.ffmetadata").write_text("\n".join(chapters) + "\n", encoding="utf-8")


def ease(u):
    v = max(0, min(1, u))
    return v * v * (3 - 2 * v)


def frames():
    for index, (start, name, title, (x, y), box, _en, _fr) in enumerate(SCENES):
        stop = SCENES[index + 1][0] if index + 1 < len(SCENES) else 60
        duration = (stop - start) * FPS
        if box:
            im = base().copy()
            d = ImageDraw.Draw(im)
            label(d, (92, 182), title, 62, "body")
            label(d, (1828, 200), f"{index:02}    /    10", 34, color=RED, anchor="rt")
            shot = Image.open(SHOTS / f"{name}.png").convert("RGB")
            assert shot.size == (2160, 1215)
            d.rectangle((90, 294, 1830, 966), outline="#916454", width=2)
        else:
            im = cover(end=name == "outro")
        for frame in range(duration):
            output = im.copy()
            d = ImageDraw.Draw(output)
            sec = frame / FPS
            if box:
                left = x + round((min(432, x + 55) - x) * (1 - ease(sec / 1.2)))
                top = y + round((min(555, y + 32) - y) * (1 - ease(sec / 1.2)))
                output.paste(shot.crop((left, top, left + 1728, top + 660)), (96, 300))
                a, b, c, e = box
                a, b, c, e = (
                    max(97, a - left + 96),
                    b - top + 300,
                    min(1823, c - left + 96),
                    e - top + 300,
                )
                progress = ease((sec - 0.7) / 0.55)
                if progress:
                    d.rounded_rectangle(
                        (a, b, a + int((c - a) * progress), e), radius=6, outline="#de4426", width=5
                    )
            d.rectangle((92, 1025, 1828, 1029), fill="#63463d")
            d.rectangle((92, 1025, 92 + int(1736 * (start + sec) / 60), 1029), fill=RED)
            blend = ease(min(frame + 1, duration - frame) / 9)
            if blend < 1:
                output = Image.blend(Image.new("RGB", SIZE, "#171818"), output, blend)
            if frame == duration // 2:
                output.resize((640, 360)).save(OUT / f"check-{index:02}.png")
            yield output


def render():
    tracks()
    encoder = subprocess.Popen(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            "1920x1080",
            "-r",
            str(FPS),
            "-i",
            "-",
            "-i",
            str(DEMO / "public/019-score.m4a"),
            "-i",
            str(OUT / "019.ffmetadata"),
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-map_metadata",
            "2",
            "-map_chapters",
            "2",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-preset",
            "veryfast",
            "-crf",
            "15",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            str(OUT / "kogarasu-0.19.0-product-film.mp4"),
        ],
        stdin=subprocess.PIPE,
    )
    with encoder:
        for image in frames():
            encoder.stdin.write(image.tobytes())
    if encoder.returncode:
        raise SystemExit(encoder.returncode)


if __name__ == "__main__" and "--covers" not in sys.argv:
    render()
