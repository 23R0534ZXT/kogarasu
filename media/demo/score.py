"""Synthesize the original Kogarasu demo score and encode it as a stereo MP3.

Run `python score.py` with NumPy, SciPy, and FFmpeg with libmp3lame installed.
All instruments are oscillators or shaped noise generated here.
"""

import argparse
import json
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from scipy import ndimage, signal
from scipy.io import wavfile

SAMPLE_RATE = 48_000
DURATION = 62
PULSE = 0.565
CUE_TIMES = (0, 5.5, 14, 23, 32, 40, 48, 56, DURATION)

# (bass, atmosphere voicing, signature melody). Pitch values are MIDI notes.
VOICINGS = (
    (38, (50, 57, 60, 65, 76), (74, 77, 81, 76, 72)),
    (38, (50, 57, 64, 65, 72), (74, 77, 81, 76, 72)),
    (34, (53, 57, 60, 62, 69), (72, 74, 77, 69, 65)),
    (38, (50, 57, 60, 64, 77), (74, 77, 81, 76, 72)),
    (31, (50, 57, 58, 65, 69), (74, 77, 81, 82, 77)),
    (34, (53, 57, 60, 62, 69), (72, 74, 77, 81, 77)),
    (36, (55, 62, 64, 67, 74), (74, 76, 79, 81, 72)),
    (38, (50, 57, 64, 65, 69), (74, 77, 81, 76, 74)),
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
    def __init__(self):
        self.mix = np.zeros((SAMPLE_RATE * DURATION, 2), dtype=np.float64)
        self.random = np.random.default_rng(20261201)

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
        for index, (at, stop) in enumerate(zip(CUE_TIMES, CUE_TIMES[1:])):
            root, chord, motif = VOICINGS[index]
            length = stop - at
            atmosphere_level = (0.038, 0.049, 0.052, 0.050, 0.055, 0.054, 0.056, 0.068)[index]
            atmosphere_length = length + 0.36 if index < 7 else length
            self.atmosphere(at, chord, atmosphere_length, atmosphere_level)
            self.kick(at, (0.23, 0.21, 0.21, 0.24, 0.20, 0.23, 0.24, 0.19)[index])
            self.accent(at, chord[2] + 12, 0.073 if index in (0, 7) else 0.057)

            if 0 < index < 7:
                self.rise(at, 0.012 if index in (3, 5, 6) else 0.008)

            signature_start = (0.38, 0.50, 0.23, 0.23, 0.50, 0.23, 0.23, 0.47)[index]
            phrase_times = (0, 0.5, 1, 1.75, 2.5) if index in (0, 7) else (0, 0.5, 1.25, 2, 2.5)
            for offset, note, level, pan in zip(
                phrase_times,
                motif,
                (0.16, 0.115, 0.139, 0.110, 0.126),
                (-0.08, 0.22, -0.22, 0.16, -0.04),
            ):
                self.pluck(at + signature_start + offset * PULSE, note, level, pan)

            if index == 0:
                self.bass(at + 0.10, root, 1.30, 0.13)
                self.bass(at + 2.27, root, 1.22, 0.115)
                self.pluck(at + 2.87, chord[-2], 0.089, -0.19)
                self.pluck(at + 3.44, chord[-1], 0.116, 0.16)
                self.kick(at + 4.52, 0.14)
            elif index == 7:
                self.bass(at + 0.09, root, 2.16, 0.17)
                self.bass(at + 2.27, root, 3.30, 0.12)
                self.pluck(at + 2.27, 62, 0.14, 0, decay=0.94)
                self.pluck(at + 2.55, 69, 0.10, -0.18, decay=0.80)
                self.pluck(at + 2.82, 77, 0.079, 0.19, decay=0.81)
                self.accent(at + 3.33, 74, 0.057)
            else:
                self.rhythm(at, length, index, root, chord, motif)

        fade_time = time_axis(2)
        self.mix[60 * SAMPLE_RATE :] *= (0.5 + 0.5 * np.cos(np.pi * fade_time / fade_time[-1]))[
            :, None
        ]
        return self.mix

    def rhythm(self, at, length, index, root, chord, motif):
        kick_beats = (2.5, 4, 6.5, 8, 10.5, 12, 14)
        for beat in kick_beats:
            offset = beat * PULSE
            if offset < length - 0.34:
                self.kick(at + offset, (0.141 if beat % 4 == 0 else 0.107) + 0.006 * index)
        for beat, duration, level in (
            (0.1, 1.45, 0.16),
            (3, 0.72, 0.135),
            (4.1, 1.17, 0.15),
            (7, 0.54, 0.12),
            (8.05, 1.35, 0.154),
            (11.5, 0.58, 0.122),
            (12.6, 0.83, 0.132),
        ):
            offset = beat * PULSE
            remaining = length - offset - 0.07
            if remaining > 0.35:
                note = root + 7 if beat == 7 and index != 2 else root
                self.bass(at + offset, note, min(remaining, duration), level)
        for beat in (1, 2.03, 3.52, 5.02, 6.03, 7.59, 9.02, 10.04, 11.55, 13.04, 14.51):
            offset = beat * PULSE
            if offset < length - 0.21:
                pan = -0.42 if int(beat) % 2 == 0 else 0.37
                level = (0.022 if int(beat) % 2 == 0 else 0.014) + 0.0015 * index
                self.tap(at + offset, level, pan)

        response = (
            (4.00, chord[2], 0.106, -0.08),
            (4.78, motif[1], 0.076, 0.22),
            (5.50, chord[-2], 0.087, -0.20),
            (6.28, motif[3], 0.092, 0.11),
            (8.00, motif[0] - 12, 0.122, -0.14),
            (8.50, motif[1], 0.080, 0.23),
            (9.25, motif[2], 0.105, -0.12),
            (10.02, motif[3], 0.086, 0.16),
            (10.75, motif[4], 0.106, -0.06),
            (12.25, chord[2], 0.091, 0.08),
            (13.01, chord[-2], 0.081, -0.12),
        )
        for beat, note, level, pan in response:
            offset = beat * PULSE
            if offset < length - 0.39:
                self.pluck(at + offset, note, level, pan, decay=0.38 if index % 2 else 0.34)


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
