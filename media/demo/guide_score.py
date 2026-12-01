"""Render the 705-second, entirely synthesized Kogarasu guide soundtrack.

Run `python guide_score.py` alongside score.py with NumPy, SciPy, and FFmpeg.
The guide adds ten 56-second instrumental passages to the demo arrangement.
"""

import argparse
import json
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from score import CHORDS, SAMPLE_RATE, THEME, Score, run_ffmpeg

INTRO_LENGTH = 139
CARD_LENGTH = 14
CARDS_PER_GROUP = 4
GROUP_LENGTH = CARDS_PER_GROUP * CARD_LENGTH
OUTRO_LENGTH = 6
TAIL_LENGTH = 0.36
BEAT = CARD_LENGTH / 24


@dataclass(frozen=True)
class Passage:
    chords: tuple[str, str, str, str]
    energy: float
    answer_order: tuple[int, int, int, int, int]


PASSAGES = (
    Passage(("Dm9", "Fmaj9/A", "Bbmaj9", "Cadd9"), 0.55, (0, 2, 4, 3, 2)),
    Passage(("Fmaj9", "Cadd9", "Gm9", "Bbmaj9"), 0.40, (2, 3, 4, 1, 0)),
    Passage(("Bbmaj9", "Fmaj9/A", "Gm9", "Cadd9"), 0.53, (1, 2, 3, 4, 2)),
    Passage(("Dm9/A", "A7sus4", "Gm9", "Fmaj9"), 0.45, (3, 1, 2, 4, 1)),
    Passage(("Gm9", "Bbmaj9", "Fmaj9", "Cadd9"), 0.61, (0, 3, 4, 2, 1)),
    Passage(("Dm9", "Fmaj9/A", "Gm9", "A7sus4"), 0.38, (2, 1, 4, 3, 0)),
    Passage(("Bbmaj9", "Cadd9", "Fmaj9", "Dm9/A"), 0.52, (1, 3, 4, 2, 3)),
    Passage(("Fmaj9", "Gm9", "Bbmaj9", "Cadd9"), 0.62, (3, 4, 2, 1, 2)),
    Passage(("Dm9/A", "Bbmaj9", "Gm9", "Cadd9"), 0.42, (0, 2, 3, 4, 2)),
    Passage(("Fmaj9", "Cadd9/G", "Bbmaj9", "A7sus4"), 0.47, (2, 3, 4, 2, 1)),
)
DURATION = INTRO_LENGTH + len(PASSAGES) * GROUP_LENGTH + OUTRO_LENGTH


def samples(seconds):
    return round(seconds * SAMPLE_RATE)


def pluck_card(score, at, chord, motif, energy, variation):
    motif_start = (0.50, 0.86, 1.19)[variation]
    for beat, note, level, pan in zip(
        (0, 0.5, 1.25, 2, 2.5),
        motif,
        (0.107, 0.085, 0.097, 0.073, 0.092),
        (-0.12, 0.22, -0.26, 0.28, 0.04),
    ):
        score.pluck(at + (beat + motif_start) * BEAT, note, level, pan, decay=0.46)

    replies = (
        (5.0, chord[1], 0.074, -0.22),
        (6.0, motif[1], 0.057, 0.14),
        (7.5, chord[3], 0.078, 0.12),
        (9.5, motif[-1], 0.076, -0.17),
        (12.0, motif[0] - 12, 0.098, -0.10),
        (12.75, motif[2], 0.071, 0.23),
        (14.0, motif[3], 0.081, 0.12),
        (15.25, motif[-1], 0.082, -0.14),
        (17.75, chord[2], 0.071, -0.14),
        (19.5, chord[4], 0.065, 0.18),
        (21.5, motif[-1], 0.063, 0.05),
    )
    for beat, note, level, pan in replies:
        if energy >= 0.5 or beat not in (6.0, 14.0):
            score.pluck(at + beat * BEAT, note, level, pan, decay=0.47)


def play_card(score, index, root, chord, motif, energy, variation):
    at = index * CARD_LENGTH
    score.atmosphere(at, chord, CARD_LENGTH + TAIL_LENGTH, 0.046 + 0.015 * energy)
    pluck_card(score, at, chord, motif, energy, variation)

    for beat in (0.08, 4.1, 8.08, 12.1, 16.08, 20.1):
        score.bass(at + beat * BEAT, root, 1.52, 0.104 + 0.053 * energy)
    for beat in (7.0, 15.0, 21.5):
        score.bass(at + beat * BEAT, root + 7, 0.68, 0.065 + 0.028 * energy)

    kick_pattern = ((0, 4, 8, 12, 16, 20), (0, 4, 8, 10.5, 12, 16, 20), (0, 4, 8, 12, 16, 18.5, 20))
    for beat in kick_pattern[variation]:
        score.kick(at + beat * BEAT, 0.077 + 0.076 * energy)
    for beat in (2.03, 6.03, 10.08, 14.05, 18.03, 22.05):
        pan = -0.42 if int(beat) % 8 == 2 else 0.42
        score.tap(at + beat * BEAT, 0.011 + 0.020 * energy, pan)
    if energy > 0.5:
        for beat, pan in ((3.58, 0.46), (11.52, -0.42), (15.53, 0.41), (19.58, -0.37)):
            score.tap(at + beat * BEAT, 0.012, pan)


def play_passage(group, passage):
    score = Score(GROUP_LENGTH + TAIL_LENGTH, seed=20261202 + group)
    first_chord = CHORDS[passage.chords[0]][1]
    score.accent(0, first_chord[2] + 12, 0.043 + 0.023 * passage.energy)
    score.accent(0.13, first_chord[-1] + 12, 0.023)
    for card, chord_name in enumerate(passage.chords):
        root, chord = CHORDS[chord_name]
        motif = tuple(chord[index] + 12 for index in passage.answer_order)
        if group == card == 0:
            motif = THEME
        play_card(score, card, root, chord, motif, passage.energy, (card + group) % 3)
    return score.mix


def score_segments():
    demo = Score().render()
    intro_end = samples(INTRO_LENGTH)
    opening = demo[:intro_end]
    release = samples(0.045)
    opening[-release:] *= np.cos(np.linspace(0, np.pi / 2, release))[:, None] ** 2
    yield opening

    segment_length = samples(GROUP_LENGTH)
    tail = np.zeros((samples(TAIL_LENGTH), 2))
    for group, passage in enumerate(PASSAGES):
        audio = play_passage(group, passage)
        audio[: len(tail)] += tail
        yield audio[:segment_length]
        tail = audio[segment_length:]

    outro = demo[-samples(OUTRO_LENGTH) :]
    outro[: len(tail)] += tail
    yield outro


def write_intermediate(path):
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-nostdin",
        "-f",
        "f32le",
        "-ar",
        str(SAMPLE_RATE),
        "-ac",
        "2",
        "-i",
        "pipe:0",
        "-c:a",
        "flac",
        "-sample_fmt",
        "s32",
        "-compression_level",
        "1",
        str(path),
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as encoder:
        assert encoder.stdin is not None
        frame_count = 0
        for segment in score_segments():
            encoder.stdin.write(segment.astype("<f4").tobytes())
            frame_count += len(segment)
        encoder.stdin.close()
        if encoder.wait():
            raise subprocess.CalledProcessError(encoder.returncode, command)
    if frame_count != samples(DURATION):
        raise ValueError(f"Expected {samples(DURATION)} audio frames, got {frame_count}")


def normalize_and_encode(intermediate, output):
    measurement = run_ffmpeg(
        "-i",
        intermediate,
        "-af",
        "loudnorm=I=-17:TP=-1.5:LRA=11:print_format=json",
        "-f",
        "null",
        "-",
        capture_output=True,
    )
    report_start = measurement.stderr.rfind("{")
    report_end = measurement.stderr.rfind("}") + 1
    report = json.loads(measurement.stderr[report_start:report_end])
    gain = min(-17 - float(report["input_i"]), -1.75 - float(report["input_tp"]))
    run_ffmpeg(
        "-v",
        "error",
        "-y",
        "-i",
        intermediate,
        "-af",
        f"volume={gain:.2f}dB",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "192k",
        "-metadata",
        "title=Kogarasu - Guide Instrumental",
        output,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output", nargs="?", type=Path, default=Path(__file__).parent / "public" / "guide-score.mp3"
    )
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="kogarasu-guide-") as temporary:
        intermediate = Path(temporary) / "guide.flac"
        write_intermediate(intermediate)
        normalize_and_encode(intermediate, args.output)


if __name__ == "__main__":
    main()
