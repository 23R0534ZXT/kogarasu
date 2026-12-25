"""Synthesize the original Kogarasu demo score and encode it as a stereo MP3.

Run `python score.py` with NumPy, SciPy, and FFmpeg with libmp3lame installed.
All instruments are oscillators or shaped noise generated here.
"""

import argparse
import json
import subprocess
import tempfile
from dataclasses import dataclass
from math import ceil
from pathlib import Path

import numpy as np
from scipy import ndimage, signal
from scipy.io import wavfile

SAMPLE_RATE = 48_000
DURATION = 145
PULSE = 0.565
CUE_TIMES = (0, 7, 18, 30, 44, 57, 71, 84, 96, 112, 129, 139, DURATION)

# The bass and pad voicings use MIDI notes.
CHORDS = {
    "Dm9": (38, (50, 57, 60, 65, 76)),
    "Dm9/A": (33, (50, 57, 60, 65, 76)),
    "Fmaj9/A": (33, (53, 60, 64, 65, 67)),
    "Fmaj9": (41, (53, 57, 60, 64, 67)),
    "Bbmaj9": (34, (53, 57, 60, 62, 69)),
    "Gm9": (31, (50, 57, 58, 65, 69)),
    "Cadd9": (36, (55, 60, 62, 64, 67)),
    "Cadd9/G": (31, (55, 60, 62, 64, 67)),
    "A7sus4": (33, (52, 55, 57, 62, 76)),
}
THEME = (74, 77, 81, 76, 72)
RESOLUTION = (74, 77, 81, 76, 74)


@dataclass(frozen=True)
class Section:
    harmony: tuple[tuple[int, str], ...]  # Each entry starts on a beat within the act.
    motif: tuple[int, ...]
    energy: float


SECTIONS = (
    Section(((0, "Dm9"),), THEME, 0.31),
    Section(((0, "Dm9"), (10, "Fmaj9/A")), THEME, 0.43),
    Section(((0, "Fmaj9"), (10, "Bbmaj9")), (72, 76, 79, 77, 72), 0.52),
    Section(((0, "Bbmaj9"), (12, "Cadd9")), (72, 74, 77, 81, 77), 0.65),
    Section(((0, "Dm9"), (12, "A7sus4")), (74, 77, 81, 84, 79), 0.76),
    Section(((0, "Gm9"), (12, "Bbmaj9")), (74, 77, 81, 82, 77), 0.39),
    Section(((0, "Fmaj9/A"), (12, "Cadd9")), (76, 79, 81, 84, 79), 0.71),
    Section(((0, "Gm9"), (10, "Dm9/A")), (77, 74, 81, 82, 77), 0.57),
    Section(((0, "Bbmaj9"), (10, "Cadd9"), (20, "A7sus4")), (77, 81, 84, 86, 81), 0.89),
    Section(((0, "Dm9/A"), (10, "Gm9"), (20, "Cadd9")), (74, 77, 81, 79, 76), 0.52),
    Section(((0, "Fmaj9"), (8, "Cadd9/G")), (72, 76, 81, 79, 74), 0.33),
    Section(((0, "Dm9"),), RESOLUTION, 0.36),
)


def time_axis(duration):
    return np.arange(round(SAMPLE_RATE * duration)) / SAMPLE_RATE


def frequency(note):
    return 440 * 2 ** ((note - 69) / 12)


def fade_edges(wave, time, attack, release):
    fade_in = np.sin(np.pi / 2 * np.minimum(time / attack, 1)) ** 2
    fade_out = np.sin(np.pi / 2 * np.minimum((time[-1] - time) / release, 1)) ** 2
    return wave * fade_in * fade_out


class Score:
    def __init__(self, duration=DURATION, *, seed=20261201):
        self.mix = np.zeros((round(SAMPLE_RATE * duration), 2), dtype=np.float64)
        self.random = np.random.default_rng(seed)

    def add(self, at, wave, level, pan=0):
        start = round(at * SAMPLE_RATE)
        stop = min(start + len(wave), len(self.mix))
        if stop <= start:
            return
        angle = (pan + 1) * np.pi / 4
        self.mix[start:stop] += (
            wave[: stop - start, None]
            * level
            * np.array(
                [
                    np.cos(angle),
                    np.sin(angle),
                ]
            )
        )

    def noise(self, time, low, high):
        source = self.random.standard_normal(len(time))
        bandpass = signal.butter(2, (low, high), btype="bandpass", fs=SAMPLE_RATE, output="sos")
        band = signal.sosfilt(bandpass, source)
        return band / np.sqrt(np.mean(band**2))

    def pluck(self, at, note, level=0.11, pan=0, decay=0.39):
        time = time_axis(2.6 * decay)
        phase = 2 * np.pi * frequency(note) * time
        bright = np.exp(-time / 0.093)
        wave = np.sin(phase + 0.60 * bright * np.sin(2 * phase)) * np.exp(-time / decay)
        wave += 0.16 * np.sin(2.003 * phase + 0.5) * np.exp(-time / 0.16)
        wave += 0.06 * np.sin(3.011 * phase + 0.2) * np.exp(-time / 0.060)
        wave += 0.04 * self.noise(time, 900, 2450) * np.exp(-time / 0.014)
        wave = fade_edges(wave, time, 0.0045, 0.17)
        self.add(at, wave, level, pan)
        self.add(at + 0.194, wave, level * 0.16, -0.62)
        self.add(at + 0.318, wave, level * 0.13, 0.65)
        self.add(at + 0.51, wave, level * 0.08, 0.15)

    def bass(self, at, note, length, level):
        time = time_axis(length)
        phase = 2 * np.pi * frequency(note) * time
        wave = np.sin(phase) + 0.21 * np.sin(2 * phase) + 0.07 * np.sin(3 * phase)
        wave *= 0.54 + 0.46 * np.exp(-time / 0.31)
        self.add(at, fade_edges(wave, time, 0.024, min(0.23, length * 0.41)), level)

    def atmosphere(self, at, notes, length, level):
        time = time_axis(length)
        for index, note in enumerate(notes):
            phase = 2 * np.pi * frequency(note) * time
            pan = (-0.13, 0.35, -0.40, 0.29, -0.28)[index]
            slow_phase = 2 * np.pi * (0.20 + 0.035 * index) * time
            wave = (0.66 + 0.13 * np.sin(slow_phase)) * np.sin(phase + index)
            wave += 0.16 * np.sin(2 * phase + 0.21 * np.sin(slow_phase * 1.5))
            wave += 0.09 * np.sin(3.0035 * phase + index / 2)
            self.add(at, fade_edges(wave, time, 0.82 if at else 0.18, 0.8), level, pan)
            wide = 0.16 * np.sin(2.006 * phase - index / 3)
            self.add(at, fade_edges(wide, time, 1.03 if at else 0.25, 1.03), level, -pan * 1.7)

    def kick(self, at, level):
        time = time_axis(0.34)
        phase = 2 * np.pi * (49 * time + 52 * 0.024 * (1 - np.exp(-time / 0.024)))
        wave = np.sin(phase) * np.exp(-time / 0.082)
        wave += 0.12 * np.sin(2.05 * phase) * np.exp(-time / 0.034)
        self.add(at, fade_edges(wave, time, 0.003, 0.055), level)

    def tap(self, at, level, pan):
        time = time_axis(0.21)
        wave = 0.82 * self.noise(time, 2200, 7100) * np.exp(-time / 0.027)
        wave += 0.38 * np.sin(2 * np.pi * 202 * time) * np.exp(-time / 0.027)
        self.add(at, fade_edges(wave, time, 0.002, 0.04), level, pan)

    def accent(self, at, note, level):
        time = time_axis(1.11)
        phase = 2 * np.pi * frequency(note) * time
        wave = 0.72 * np.sin(phase) * np.exp(-time / 0.39)
        wave += 0.11 * np.sin(2.008 * phase + 0.8) * np.exp(-time / 0.17)
        wave += 0.05 * self.noise(time, 1250, 4200) * np.exp(-time / 0.09)
        wave = fade_edges(wave, time, 0.007, 0.31)
        self.add(at, wave, level, -0.28)
        self.add(at + 0.038, wave, level * 0.45, 0.52)

    def rise(self, end, level):
        time = time_axis(0.405)
        wave = self.noise(time, 1020, 3650)
        swell = fade_edges(wave, time, 0.36, 0.035)
        self.add(end - 0.407, swell, level, -0.12)

    def render(self):
        closing_index = len(SECTIONS) - 1
        for index, (at, stop, section) in enumerate(zip(CUE_TIMES, CUE_TIMES[1:], SECTIONS)):
            length = stop - at
            root, chord = CHORDS[section.harmony[0][1]]
            self.kick(at, 0.196 + 0.062 * section.energy)
            self.accent(at, chord[2] + 12, 0.073 if index in (0, closing_index) else 0.057)
            if index:
                self.rise(at, 0.006 + 0.007 * section.energy)

            if index == 0:
                self.atmosphere(at, chord, length + 0.36, 0.041)
                self.signature(at + 0.38, section.motif, spacious=True)
                self.bass(at + 0.10, root, 1.30, 0.13)
                self.bass(at + 2.27, root, 1.22, 0.115)
                self.pluck(at + 2.87, chord[-2], 0.089, -0.19)
                self.pluck(at + 3.44, chord[-1], 0.116, 0.16)
                self.kick(at + 4.52, 0.14)
                self.bass(at + 4.67, root, 1.70, 0.095)
                self.pluck(at + 5.09, 69, 0.104, -0.10, decay=0.64)
                self.pluck(at + 5.65, 72, 0.084, 0.20, decay=0.57)
            elif index == closing_index:
                self.atmosphere(at, chord, length, 0.068)
                self.signature(at + 0.47, section.motif, spacious=True)
                self.bass(at + 0.09, root, 2.16, 0.17)
                self.bass(at + 2.27, root, 3.30, 0.12)
                self.pluck(at + 2.27, 62, 0.14, 0, decay=0.94)
                self.pluck(at + 2.55, 69, 0.10, -0.18, decay=0.80)
                self.pluck(at + 2.82, 77, 0.079, 0.19, decay=0.81)
                self.accent(at + 3.33, 74, 0.057)
            else:
                self.develop(at, length, section, index)

        fade_time = time_axis(2)
        self.mix[-len(fade_time) :] *= (0.5 + 0.5 * np.cos(np.pi * fade_time / fade_time[-1]))[
            :, None
        ]
        return self.mix

    def signature(self, at, motif, spacious=False, level=1):
        beats = (0, 0.5, 1, 1.75, 2.5) if spacious else (0, 0.5, 1.25, 2, 2.5)
        for beat, note, volume, pan in zip(
            beats,
            motif,
            (0.16, 0.115, 0.139, 0.110, 0.126),
            (-0.08, 0.22, -0.22, 0.16, -0.04),
        ):
            self.pluck(at + beat * PULSE, note, level * volume, pan)

    def develop(self, at, length, section, index):
        stops = [beat * PULSE for beat, _ in section.harmony[1:]] + [length]
        for part, ((beat, chord_name), stop) in enumerate(zip(section.harmony, stops)):
            offset = beat * PULSE
            start = at + offset
            root, chord = CHORDS[chord_name]
            energy = section.energy
            if index == 5 and part:
                energy += 0.17
            if index == len(SECTIONS) - 2 and part:
                energy -= 0.09
            self.atmosphere(start, chord, stop - offset + 0.36, 0.045 + 0.016 * energy)
            self.rhythm(start, stop - offset, root, energy, (index + part) % 3)

            if part == 0:
                self.signature(start + (0.50 if energy < 0.5 else 0.23), section.motif)
            else:
                answer = (
                    chord[1] + 12,
                    chord[2] + 12,
                    chord[-1] + 12,
                    chord[-2] + 12,
                    chord[2] + 12,
                )
                self.signature(
                    start + 0.19, answer, spacious=energy < 0.5, level=0.79 + 0.17 * energy
                )

            response = (
                (4.00, chord[2], 0.106, -0.08),
                (4.78, chord[-2] + 12, 0.076, 0.22),
                (5.50, chord[-1], 0.087, -0.20),
                (6.28, chord[2] + 12, 0.092, 0.11),
                (8.00, chord[1], 0.122, -0.14),
                (8.50, chord[-2], 0.080, 0.23),
                (9.25, chord[-1] + 12, 0.105, -0.12),
                (10.02, chord[2] + 12, 0.086, 0.16),
                (10.75, chord[0] + 12, 0.106, -0.06),
            )
            for response_beat, note, volume, pan in response:
                response_offset = response_beat * PULSE
                if offset + response_offset < stop - 0.30:
                    self.pluck(start + response_offset, note, volume * (0.65 + 0.4 * energy), pan)
            if energy > 0.65:
                self.accent(start + 3.45 * PULSE, chord[-1] + 12, 0.028)
                self.accent(start + 7.25 * PULSE, chord[-2] + 12, 0.023)

    def rhythm(self, at, length, root, energy, variation):
        for bar in range(0, ceil(length / (4 * PULSE))):
            downbeat = 4 * bar
            syncopation = (2.5, 2.75, 3.0)[(bar + variation) % 3]
            if bar and downbeat * PULSE < length - 0.19:
                self.kick(at + downbeat * PULSE, 0.104 + 0.067 * energy)
            if energy > 0.5 or bar % 2 == 0:
                offset = (downbeat + syncopation) * PULSE
                if offset < length - 0.32:
                    self.kick(at + offset, 0.075 + 0.068 * energy)

            for beat, note, duration, volume in (
                (0.11, root, 1.43, 0.108 + 0.082 * energy),
                (3.13, root + 7 if bar % 2 else root, 0.42, 0.079 + 0.050 * energy),
            ):
                offset = (downbeat + beat) * PULSE
                available = length - offset - 0.13
                if available > 0.21:
                    self.bass(at + offset, note, min(duration, available), volume)

            for beat, volume, pan in (
                (1.03, 0.025, -0.41),
                (2.55, 0.014, 0.42),
                (3.53, 0.021, 0.29),
            ):
                offset = (downbeat + beat) * PULSE
                if offset < length - 0.21 and (energy > 0.47 or beat == 1.03):
                    self.tap(at + offset, volume * (0.45 + energy), pan)

            if energy > 0.7:
                for beat, pan in ((0.53, 0.47), (1.78, -0.44), (3.03, 0.36)):
                    offset = (downbeat + beat) * PULSE
                    if offset < length - 0.20:
                        self.tap(at + offset, 0.011 + 0.005 * energy, pan)


def run_ffmpeg(*args, capture_output=False):
    return subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", *map(str, args)],
        check=True,
        capture_output=capture_output,
        text=True,
    )


def loudness(wav):
    result = run_ffmpeg(
        "-i",
        wav,
        "-af",
        "loudnorm=I=-17:TP=-1.5:LRA=11:print_format=json",
        "-f",
        "null",
        "-",
        capture_output=True,
    )
    report_start = result.stderr.rfind("{")
    report_end = result.stderr.rfind("}") + 1
    return float(json.loads(result.stderr[report_start:report_end])["input_i"])


def master(mix, wav):
    wavfile.write(wav, SAMPLE_RATE, mix.astype(np.float32))
    mix *= 10 ** ((-17 - loudness(wav)) / 20)
    # Constrain short transients without narrowing the stereo image.
    peak = ndimage.maximum_filter1d(np.max(np.abs(mix), axis=1), size=1201)
    ceiling = 10 ** (-1.9 / 20)
    gain = np.minimum(1, ceiling / np.maximum(peak, ceiling))
    mix *= ndimage.gaussian_filter1d(gain, sigma=120)[:, None]
    wavfile.write(wav, SAMPLE_RATE, mix.astype(np.float32))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output", nargs="?", type=Path, default=Path(__file__).parent / "public" / "score.mp3"
    )
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temporary:
        wav = Path(temporary) / "score.wav"
        master(Score().render(), wav)
        run_ffmpeg(
            "-loglevel",
            "error",
            "-y",
            "-i",
            wav,
            "-c:a",
            "libmp3lame",
            "-b:a",
            "320k",
            "-metadata",
            "title=Kogarasu - Instrumental Score",
            args.output,
        )


if __name__ == "__main__":
    main()
