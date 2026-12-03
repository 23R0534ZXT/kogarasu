"""Ink and Signal — the original instrumental score for Kogarasu 0.16.3.

Render with: python product_score.py [output.mp3]
Requires Python 3.10+, NumPy, SciPy, ffmpeg with libmp3lame, and ffprobe.
No recordings, soundfonts or network services are used. The output is 104 bars
in 4/4 at 96 BPM. Its decoded duration is exactly 260 seconds at 48 kHz.
"""

import argparse
import json
import math
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from scipy import signal
from scipy.io import wavfile

RATE = 48_000
BEAT = 60 / 96
BAR = 4 * BEAT
DURATION = 104 * BAR
FRAMES = round(RATE * DURATION)
SEED = 163_104
TARGET_LUFS = -17
TAU = 2 * np.pi

# Bass note, then the open-position harmony for the strings. D and A often
# keep ringing underneath a change of bass, as they do on sympathetic strings.
HARMONY = {
    "D": (38, (50, 57, 65, 69)),
    "D5": (38, (50, 57, 62, 69)),
    "B": (34, (53, 57, 62, 67)),
    "G": (31, (50, 58, 65, 69)),
    "E": (39, (51, 58, 62, 67)),
    "F": (41, (53, 57, 62, 67)),
    "A": (33, (52, 55, 62, 69)),
    "C": (36, (50, 55, 60, 67)),
}

# Original two-bar phrases. Each triplet is a beat, MIDI note and relative
# touch. The small second and wide fourth in 'ink' are answered by 'reed'.
PHRASES = {
    "ink": [
        (0.5, 69, 1.0),
        (1.25, 70, 0.69),
        (2.75, 74, 0.94),
        (4.5, 69, 0.81),
        (5.75, 67, 0.69),
    ],
    "reed": [
        (0.0, 62, 0.83),
        (1.5, 67, 0.77),
        (3.25, 69, 0.85),
        (5.5, 63, 0.73),
        (6.25, 62, 0.95),
    ],
    "print": [
        (0, 67, 0.84),
        (1.75, 69, 0.82),
        (2.5, 70, 0.70),
        (4.5, 74, 0.92),
        (6.75, 70, 0.64),
    ],
    "shore": [(0.25, 70, 0.94), (1.5, 69, 0.77), (3.5, 65, 0.82), (5.0, 62, 0.68)],
    "lift": [
        (0.5, 69, 0.94),
        (1.25, 70, 0.68),
        (2.75, 77, 1),
        (3.75, 74, 0.66),
        (5.5, 70, 0.80),
        (6.5, 69, 0.70),
    ],
    "thread": [
        (0.0, 67, 0.80),
        (0.75, 69, 0.66),
        (2.25, 74, 0.90),
        (3.5, 72, 0.69),
        (5, 67, 0.83),
        (6.75, 69, 0.62),
    ],
    "shadow": [(1.0, 62, 0.90), (2.75, 63, 0.65), (4.5, 67, 0.86)],
    "still": [(0.25, 74, 0.80), (3.25, 70, 0.69), (5.75, 67, 0.74)],
    "arc": [
        (0.5, 74, 0.95),
        (1.75, 77, 0.70),
        (2.5, 79, 0.84),
        (4.25, 81, 0.94),
        (5.25, 79, 0.68),
        (6.25, 74, 0.78),
    ],
    "turn": [
        (0.25, 79, 0.84),
        (1.5, 77, 0.66),
        (2.75, 74, 0.85),
        (4.0, 70, 0.68),
        (5.75, 74, 0.92),
    ],
    "fall": [
        (0.5, 77, 0.85),
        (2.0, 74, 0.75),
        (3.5, 70, 0.85),
        (5.5, 67, 0.72),
        (6.75, 65, 0.62),
    ],
    "home": [
        (0.5, 69, 0.90),
        (2.0, 70, 0.66),
        (3.5, 67, 0.72),
        (5.0, 63, 0.67),
        (6.25, 62, 1),
    ],
    "rest": [],
}

# Four bars per row, with two distinct two-bar phrases. Energy affects playing
# dynamics and articulation; the orchestration changes independently by act.
ARRANGEMENT = (
    # 0:00   First light. Solo statement and the first answering resonance.
    ("D5", "D5", "ink", "reed", 0.26),
    ("B", "A", "still", "shadow", 0.33),
    # 0:20   A working pulse. Low strings play between the melody's attacks.
    ("D", "B", "ink", "shore", 0.44),
    ("G", "A", "print", "reed", 0.48),
    ("B", "F", "lift", "shore", 0.52),
    ("E", "A", "still", "thread", 0.56),
    # 1:00   Forward movement. Bowed counterlines enter above the bass.
    ("D", "G", "ink", "thread", 0.61),
    ("B", "C", "lift", "print", 0.64),
    ("F", "G", "arc", "shore", 0.70),
    ("E", "A", "fall", "shadow", 0.59),
    # 1:40   Space. Half-time, open harmonics and a lower answering voice.
    ("D5", "E", "shadow", "rest", 0.28),
    ("B", "G", "still", "reed", 0.34),
    ("E", "B", "rest", "shore", 0.32),
    ("G", "A", "print", "shadow", 0.43),
    # 2:20   Interlocking low strings, asymmetric wood and membrane strokes.
    ("D5", "G", "ink", "print", 0.58),
    ("E", "A", "thread", "reed", 0.67),
    ("D", "B", "lift", "shore", 0.71),
    ("G", "C", "thread", "turn", 0.76),
    ("B", "A", "fall", "print", 0.71),
    # 3:10   Long upper strings and the motif heard in its highest register.
    ("D", "B", "lift", "arc", 0.82),
    ("F", "C", "turn", "thread", 0.88),
    ("G", "E", "arc", "fall", 0.92),
    ("B", "A", "lift", "turn", 0.78),
    # 3:50   Reprise and measured final cadence. Last four bars are hand scored.
    ("F", "G", "ink", "shore", 0.50),
    ("E", "A", "shadow", "home", 0.36),
    ("D5", "D5", "rest", "rest", 0.25),
)


def hz(note):
    return 440 * 2 ** ((note - 69) / 12)


def axis(seconds):
    return np.arange(round(seconds * RATE), dtype=np.float64) / RATE


def edge(t, attack, release):
    a = np.minimum(t / attack, 1)
    b = np.minimum((t[-1] - t) / release, 1)
    return (0.5 - 0.5 * np.cos(np.pi * a)) * (0.5 - 0.5 * np.cos(np.pi * b))


class Ensemble:
    def __init__(self):
        self.rng = np.random.default_rng(SEED)
        self.dry = np.zeros((FRAMES, 2), dtype=np.float32)
        self.room = np.zeros((FRAMES, 2), dtype=np.float32)

    def put(self, at, mono, gain, pan=0, send=0.18):
        start = round(at * RATE)
        stop = min(start + len(mono), FRAMES)
        if start < 0 or stop <= start:
            return
        angle = (1 + pan) * np.pi / 4
        gains = np.array([np.cos(angle), np.sin(angle)], dtype=np.float32) * gain
        stereo = np.asarray(mono[: stop - start], dtype=np.float32)[:, None] * gains
        self.dry[start:stop] += stereo
        self.room[start:stop] += stereo * send

    def noise(self, t, low, high):
        sos = signal.butter(2, (low, high), btype="bandpass", fs=RATE, output="sos")
        n = signal.sosfilt(sos, self.rng.standard_normal(len(t)))
        return n / max(0.001, np.sqrt(np.mean(n * n)))

    def string(self, at, note, touch, pan, *, ring=1.0, pressed=False, muted=False):
        """A picked string with a pick-position notch, body modes and bridge wire."""
        f = hz(note)
        decay = (1.08 if not muted else 0.33) * ring * (330 / f) ** 0.13
        t = axis(min(5.2, 4.4 * decay + 0.18))
        pick = self.rng.uniform(0.115, 0.165) if not muted else self.rng.uniform(0.22, 0.29)
        # A player can press the non-speaking side of the bridge after the attack.
        bend = (5.0 if pressed else 0.5) * (1 - np.exp(-t / 0.095)) * np.exp(-t / 0.52)
        phase = TAU * f * np.cumsum(2 ** (bend / 1200)) / RATE
        chosen = np.zeros_like(t)
        for h in range(1, min(15, int(14500 / f)) + 1):
            partial = h * math.sqrt(1 + 0.000052 * h * h)
            weight = np.sin(np.pi * h * pick) / (h**1.40 * np.sin(np.pi * pick))
            harmonic_decay = decay / (1 + 0.19 * (h - 1) ** 1.30)
            chosen += weight * np.sin(partial * phase + 0.11 * h) * np.exp(-t / harmonic_decay)
        chosen += 0.095 * np.sin(phase * 2.003 + 0.48) * np.exp(-t / (decay * 0.89))
        # Two short soundboard modes and the friction of the plectrum.
        chosen += 0.10 * np.sin(TAU * 182 * t) * np.exp(-t / 0.031)
        chosen += 0.055 * np.sin(TAU * 316 * t) * np.exp(-t / 0.019)
        attack_len = min(len(t), round(0.075 * RATE))
        chosen[:attack_len] += (
            0.067 * self.noise(t[:attack_len], 1200, 4900) * np.exp(-t[:attack_len] / 0.009)
        )
        chosen *= edge(t, 0.0034 if muted else 0.0045, 0.12)
        self.put(at, chosen, touch, pan, 0.18 if muted else 0.34)

    def choir(self, at, notes, length, gain, opening=False):
        """Soft bowed ensemble with independent pitch drift in each section."""
        for n, note in enumerate(notes):
            t = axis(length)
            pan = (-0.56, 0.28, -0.16, 0.60)[n]
            drift = self.rng.uniform(0, TAU)
            for detune, shift, amp in ((-3.1, -0.10, 1), (3.7, 0.10, 0.78)):
                f = hz(note + detune / 100)
                # Bow speed changes slowly; the vibrato changes pitch, not volume.
                phase = (
                    TAU * f * t
                    + 0.105 * np.sin(TAU * (4.17 + 0.13 * n) * t + drift)
                    + 0.73 * np.sin(TAU * (0.081 + 0.011 * n) * t + drift + shift)
                )
                wave = (
                    np.sin(phase) + 0.28 * np.sin(2 * phase + 0.3) + 0.17 * np.sin(3 * phase - 0.2)
                )
                wave += (
                    0.072 * np.sin(4 * phase)
                    + 0.037 * np.sin(5 * phase)
                    + 0.022 * np.sin(7 * phase)
                )
                wave *= (0.88 + 0.12 * np.sin(TAU * 0.16 * t + drift)) * edge(
                    t, 0.33 if opening else 1.02, 0.83
                )
                self.put(at + n * 0.014, wave, gain * amp, pan + shift, 0.38)

    def bowed_line(self, bar, notes, level):
        for beat, note, length in notes:
            t = axis(length * BEAT)
            f = hz(note)
            vibrato = 0.13 * np.sin(TAU * 4.6 * t) * (1 - np.exp(-t / 0.40))
            phase = TAU * f * t + vibrato + 0.15 * np.sin(TAU * 0.39 * t)
            form = (
                np.sin(phase)
                + 0.42 * np.sin(2 * phase - 0.18)
                + 0.25 * np.sin(3 * phase + 0.3)
                + 0.091 * np.sin(5 * phase)
            )
            form *= edge(t, 0.21, 0.29)
            self.put(bar * BAR + beat * BEAT, form, level, -0.26, 0.37)

    def bass(self, at, note, length, level):
        t = axis(length)
        f = hz(note)
        phase = TAU * f * t
        front = np.exp(-t / 0.20)
        wave = (
            np.sin(phase)
            + (0.16 + 0.22 * front) * np.sin(2 * phase + 0.1)
            + 0.10 * front * np.sin(3 * phase)
        )
        wave *= (0.62 + 0.38 * np.exp(-t / 1.05)) * edge(t, 0.020, min(0.15, length * 0.36))
        self.put(at, wave, level, 0, 0.055)

    def drum(self, at, level, *, high=False, pan=0):
        t = axis(0.74 if not high else 0.44)
        base = 62 if not high else 146
        phase = TAU * (base * t + (3.5 if not high else 1.9) * (1 - np.exp(-t / 0.039)))
        wave = np.sin(phase) * np.exp(-t / (0.126 if not high else 0.076))
        wave += 0.34 * np.sin(1.59 * phase + 0.5) * np.exp(-t / 0.078)
        wave += 0.12 * np.sin(2.16 * phase) * np.exp(-t / 0.047)
        wave += 0.09 * self.noise(t, 480, 2900) * np.exp(-t / 0.014)
        self.put(at, wave * edge(t, 0.0022, 0.040), level, pan, 0.19 if high else 0.095)

    def bamboo(self, at, level, pan, raised=False):
        t = axis(0.135)
        freq = 1043 if raised else 723
        wave = np.sin(TAU * freq * t) * np.exp(-t / 0.018) + 0.43 * np.sin(
            TAU * freq * 2.52 * t
        ) * np.exp(-t / 0.011)
        wave += 0.21 * self.noise(t, 1040, 6400) * np.exp(-t / 0.006)
        self.put(at, wave * edge(t, 0.0019, 0.021), level, pan, 0.26)

    def brush(self, at, level, pan):
        t = axis(0.12)
        wav = self.noise(t, 3900, 9500) * np.exp(-t / 0.022) * edge(t, 0.006, 0.02)
        self.put(at, wav, level, pan, 0.21)

    def bell(self, at, note, level, pan):
        t = axis(4.5)
        modes = (
            (1, 1, 1.15),
            (2.005, 0.34, 0.86),
            (2.71, 0.085, 0.48),
            (4.03, 0.095, 0.34),
            (5.38, 0.040, 0.29),
        )
        wave = sum(
            a * np.sin(TAU * hz(note) * ratio * t) * np.exp(-t / tau) for ratio, a, tau in modes
        )
        self.put(at, wave * edge(t, 0.005, 0.35), level, pan, 0.62)

    def breath(self, end, length, level):
        t = axis(length)
        swell = (t / length) ** 2.8 * edge(t, 0.45, 0.10)
        self.put(end - length, self.noise(t, 430, 3300) * swell, level, -0.47, 0.65)
        self.put(
            end - length + 0.019,
            self.noise(t, 750, 5000) * swell,
            level * 0.68,
            0.47,
            0.58,
        )

    def lead(self, bar, name, energy):
        for i, (beat, note, touch) in enumerate(PHRASES[name]):
            # Only the hand-played parts move off the electronic grid.
            start = bar * BAR + beat * BEAT + self.rng.uniform(-0.011, 0.011)
            pan = -0.16 + 0.075 * np.sin(i * 1.74 + 0.30 * bar)
            self.string(
                start,
                note,
                (0.138 + 0.038 * energy) * touch,
                pan,
                ring=1.0 if energy > 0.40 else 1.17,
                pressed=i in (1, 3),
            )

    def backing_strings(self, bar, chord, energy, active):
        arp = (chord[0], chord[1], chord[2], chord[1])
        if active == "quiet":
            events = ((1.5, 1), (3.25, 2)) if bar % 2 else ((2.5, 0),)
        elif active == "step":
            events = ((0.75, 0), (2.5, 1), (3.5, 2)) if bar % 2 == 0 else ((0.5, 0), (2.25, 2))
        else:
            events = (
                ((0.75, 0), (1.5, 1), (2.75, 2), (3.5, 3))
                if bar % 2 == 0
                else ((0.50, 0), (1.75, 2), (2.5, 1), (3.25, 2))
            )
        for i, (beat, index) in enumerate(events):
            self.string(
                bar * BAR + beat * BEAT + self.rng.uniform(-0.009, 0.012),
                arp[index],
                (0.038 + 0.019 * energy) * (0.80 if i % 2 else 1),
                0.32 if i % 2 else 0.20,
                ring=0.88,
                muted=True,
            )

    def rhythm(self, bar, root, energy):
        at = bar * BAR
        if bar < 8:
            if bar in (2, 4, 6):
                self.bass(at + 0.045, root, 1.70, 0.101)
            return
        if bar < 24:
            funk = ((0, 1.48), (2.75, 0.50)) if bar % 2 == 0 else ((0, 1.0), (2, 0.82))
            kick, stick, brush = (0,), ((2, 0.40),), (1.5, 3.5)
        elif bar < 40:
            funk = ((0, 1.1), (1.75, 0.59), (3, 0.69))
            kick, stick, brush = (0, 2.5), ((1, 0.54), (3, 0.72)), (0.5, 1.5, 2.5, 3.5)
        elif bar < 56:
            funk = ((0, 2.65),) if bar % 2 == 0 else ((1, 1.50),)
            kick, stick, brush = (
                ((0,) if bar % 4 == 0 else ()),
                (),
                ((3.5,) if bar % 2 else ()),
            )
        elif bar < 76:
            funk = ((0, 0.84), (1.5, 0.75), (3, 0.64)) if bar % 2 == 0 else ((0, 1.16), (2.5, 0.92))
            kick, stick, brush = (
                ((0, 2.5) if bar % 2 == 0 else (0,)),
                ((1.5, 0.65), (3, 0.85)),
                (0.5, 1.5, 2.5, 3.5),
            )
        elif bar < 92:
            funk = ((0, 1), (1.5, 0.63), (2.75, 0.94))
            kick, stick, brush = (
                (0, 2.5),
                ((1, 0.75), (3, 0.88)),
                (0.5, 1, 1.5, 2.5, 3.5),
            )
        else:
            funk = ((0, 2.20),) if bar % 2 == 0 else ((1, 1.22),)
            kick, stick, brush = ((0,) if bar < 96 and bar % 2 == 0 else ()), (), ()
        for beat, length in funk:
            note = root + (7 if beat >= 2.7 and bar % 2 else 0)
            self.bass(at + beat * BEAT + 0.016, note, length * BEAT, 0.087 + 0.074 * energy)
        for beat in kick:
            self.drum(at + beat * BEAT, (0.115 + 0.112 * energy) * (0.86 if beat else 1))
        for beat, volume in stick:
            self.bamboo(
                at + beat * BEAT + self.rng.uniform(0.004, 0.016),
                (0.043 + 0.034 * energy) * volume,
                0.42 if beat < 2 else -0.31,
                raised=beat < 2,
            )
        for i, beat in enumerate(brush):
            if (bar + i) % 7:
                self.brush(
                    at + beat * BEAT + 0.007,
                    (0.011 + 0.014 * energy) * (0.7 if i % 2 else 1),
                    0.36 if i % 2 else -0.37,
                )
        if 56 <= bar < 92 and bar % 4 == 3:
            for beat, strength, pan in (
                (2, 0.46, -0.24),
                (2.75, 0.31, 0.06),
                (3.5, 0.68, 0.26),
            ):
                self.drum(at + beat * BEAT, strength * 0.102, high=True, pan=pan)

    def finish(self):
        # The downbeat at 4:10 starts a final question. At 4:16 the open fifth
        # and last bent D ring into the same room as the very first note.
        at = 100 * BAR
        self.choir(at, HARMONY["D5"][1], 9.55, 0.026)
        self.bass(at + 0.02, 38, 3.7, 0.143)
        self.drum(at, 0.116)
        for offset, note, level, pan in (
            (0.33, 69, 0.149, -0.13),
            (1.04, 70, 0.107, -0.09),
            (2.39, 67, 0.139, -0.16),
            (3.53, 63, 0.100, -0.11),
            (4.28, 62, 0.143, -0.12),
            (5.22, 57, 0.082, 0.08),
            (5.66, 69, 0.114, 0.18),
            (6.13, 74, 0.161, -0.11),
        ):
            self.string(at + offset, note, level, pan, ring=1.36, pressed=note in (63, 74))
        self.bass(at + 5.23, 38, 3.42, 0.112)
        self.bell(at + 6.17, 74, 0.043, 0.30)

    def render(self):
        for group, (left, right, first, answer, energy) in enumerate(ARRANGEMENT[:-1]):
            bar = group * 4
            for half, (symbol, phrase) in enumerate(((left, first), (right, answer))):
                b = bar + 2 * half
                root, chord = HARMONY[symbol]
                self.choir(
                    b * BAR,
                    chord,
                    2 * BAR + 0.80,
                    0.018 + 0.0195 * energy,
                    opening=b == 0,
                )
                self.lead(b, phrase, energy)
                for k in (b, b + 1):
                    self.rhythm(k, root, energy)
                    if 5 <= k < 99:
                        active = (
                            "quiet"
                            if k < 8 or 40 <= k < 56 or k >= 92
                            else "step"
                            if k < 24 or k < 40 and k % 4 == 3
                            else "moving"
                        )
                        self.backing_strings(k, chord, energy, active)
            if group in (6, 8, 14, 16, 19, 21):
                upper = HARMONY[left][1]
                following = HARMONY[right][1]
                self.bowed_line(
                    bar,
                    (
                        (0.2, upper[1], 3.1),
                        (4.0, upper[2], 3.40),
                        (8.5, following[1], 2.7),
                        (12, following[2], 3.35),
                    ),
                    0.038 if group < 19 else 0.053,
                )
            if group in (10, 12):
                self.bowed_line(bar, ((6.1, 55, 2.9), (9.5, 58, 3.8), (13.5, 57, 2.2)), 0.039)
            if group in (0, 1, 6, 10, 14, 19, 21, 23):
                tone = 81 if group in (0, 6, 19, 23) else HARMONY[left][1][2] + 12
                self.bell(bar * BAR + 0.09, tone, 0.039 + 0.011 * energy, 0.49)
            if group in (2, 6, 10, 14, 19, 23):
                self.breath(
                    bar * BAR,
                    1.45 if group in (6, 19) else 0.91,
                    0.018 + 0.022 * energy,
                )
            if group in (18, 20, 21, 22):
                # Bright answering harmonics arrive in the spaces after the theme.
                self.string(bar * BAR + 7.5 * BEAT, 81, 0.050, 0.50, ring=0.78)
                self.bell(bar * BAR + 13.5 * BEAT, 86, 0.029, 0.48)
        self.bass(0.07, 38, 3.2, 0.144)
        self.drum(0.031, 0.119)
        self.finish()
        return self.space()

    def space(self):
        # A deterministic room impulse: wall reflections followed by diffuse,
        # frequency-dependent decay. Each side hears some of the opposite wall.
        output = self.dry
        for chan in range(2):
            t = axis(2.16)
            impulse = np.zeros(len(t), dtype=np.float32)
            for delay, level in (
                (0.027, 0.22),
                (0.044, 0.17),
                (0.069, 0.14),
                (0.112, 0.12),
                (0.159, 0.085),
            ):
                i = round((delay + chan * 0.005 * (1 if delay < 0.08 else -1)) * RATE)
                impulse[i] = level
            delay = 0.071 + chan * 0.008
            tail = self.noise(t, 165, 2450) * np.exp(-t / 0.43) + 0.30 * self.noise(
                t, 1700, 6900
            ) * np.exp(-t / 0.25)
            tail *= edge(t, 0.088, 0.21)
            tail[: round(delay * RATE)] = 0
            impulse += np.asarray(0.46 * tail / np.sqrt(np.sum(tail * tail)), dtype=np.float32)
            send = 0.70 * self.room[:, chan] + 0.30 * self.room[:, 1 - chan]
            wet = signal.oaconvolve(send, impulse, mode="full")[:FRAMES]
            output[:, chan] += wet
        # The final reverberation is printed into the master; a brief fade clears its tail.
        release = round(1.05 * RATE)
        output[-release:] *= np.linspace(1, 0, release, dtype=np.float32)[:, None] ** 1.4
        return output


def measured(path):
    command = [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-i",
        str(path),
        "-af",
        "loudnorm=I=-17:TP=-1.7:LRA=14:print_format=json",
        "-f",
        "null",
        "-",
    ]
    log = subprocess.run(command, check=True, capture_output=True, text=True).stderr
    return json.loads(log[log.rfind("{") : log.rfind("}") + 1])


def encode(wav, target, gain):
    # Apply one static gain so the act-to-act changes survive mastering. A
    # channel-linked look-ahead limiter only catches the topmost transients.
    filt = f"volume={gain:.5f}dB,alimiter=limit=0.795:attack=4:release=65:level=false:latency=true"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-nostdin",
            "-i",
            str(wav),
            "-af",
            filt,
            "-c:a",
            "libmp3lame",
            "-ar",
            str(RATE),
            "-b:a",
            "320k",
            "-write_xing",
            "1",
            "-metadata",
            "title=Ink and Signal",
            "-metadata",
            "album=Kogarasu 0.16.3",
            "-metadata",
            "comment=Original synthesized instrumental for the Kogarasu product film.",
            str(target),
        ],
        check=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output",
        nargs="?",
        type=Path,
        default=Path(__file__).parent / "public" / "product" / "product-score.mp3",
    )
    target = parser.parse_args().output.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    # All temporary files stay beside the requested output.
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".render-") as stage:
        wav = Path(stage) / "mix.wav"
        wavfile.write(wav, RATE, Ensemble().render())
        dry = measured(wav)
        gain = TARGET_LUFS - float(dry["input_i"])
        output = Path(stage) / "score.mp3"
        encode(wav, output, gain)
        final = measured(output)
        if abs(float(final["input_i"]) - TARGET_LUFS) > 0.13:
            gain += TARGET_LUFS - float(final["input_i"])
            encode(wav, output, gain)
            final = measured(output)
        if abs(float(final["input_i"]) - TARGET_LUFS) > 0.25 or float(final["input_tp"]) > -1.0:
            raise RuntimeError(f"Master outside target: {final}")
        output.replace(target)
        print(
            f"{target.name}: {DURATION:.3f}s | {final['input_i']} LUFS | "
            f"{final['input_tp']} dBTP | LRA {final['input_lra']} LU"
        )


if __name__ == "__main__":
    main()
