"""Synthesise an LTC waveform for testing the decoder.

Produces a mono float32 array carrying biphase-mark encoded SMPTE LTC at the
requested frame rate and sample rate.
"""

from __future__ import annotations

from typing import Iterable

import numpy as np


SYNC_BITS = "0011111111111101"  # bits 64..79 — transmitted in order
FRAME_BITS = 80


def _bcd_lsb(value: int, width: int) -> str:
    """Return ``value`` as a little-endian bit string of length ``width``."""
    return "".join("1" if (value >> i) & 1 else "0" for i in range(width))


def encode_frame(hours: int, minutes: int, seconds: int, frames: int,
                 *, drop_frame: bool = False) -> str:
    """Return the 80-bit LTC frame as a string of '0'/'1' in wire order."""
    f_units = frames % 10
    f_tens = frames // 10
    s_units = seconds % 10
    s_tens = seconds // 10
    m_units = minutes % 10
    m_tens = minutes // 10
    h_units = hours % 10
    h_tens = hours // 10

    bits = (
        _bcd_lsb(f_units, 4)            # 0..3
        + "0000"                         # 4..7   user
        + _bcd_lsb(f_tens, 2)            # 8..9
        + ("1" if drop_frame else "0")   # 10
        + "0"                             # 11    color frame
        + "0000"                         # 12..15 user
        + _bcd_lsb(s_units, 4)            # 16..19
        + "0000"                         # 20..23 user
        + _bcd_lsb(s_tens, 3)            # 24..26
        + "0"                             # 27    polarity / BGF0
        + "0000"                         # 28..31 user
        + _bcd_lsb(m_units, 4)            # 32..35
        + "0000"                         # 36..39 user
        + _bcd_lsb(m_tens, 3)            # 40..42
        + "0"                             # 43    BGF0 / polarity
        + "0000"                         # 44..47 user
        + _bcd_lsb(h_units, 4)            # 48..51
        + "0000"                         # 52..55 user
        + _bcd_lsb(h_tens, 2)            # 56..57
        + "00"                           # 58..59 BGF1/BGF2
        + "0000"                         # 60..63 user
        + SYNC_BITS                       # 64..79
    )
    assert len(bits) == FRAME_BITS
    return bits


def bits_to_waveform(bit_stream: Iterable[str],
                     sample_rate: int,
                     fps: float,
                     amplitude: float = 0.6,
                     start_level: int = 1) -> np.ndarray:
    """Render bit strings as biphase-mark audio.

    ``bit_stream`` is an iterable of '0'/'1' characters. Each bit cell occupies
    ``sample_rate / fps / 80`` samples; '1' has a mid-cell transition, '0' has
    none.
    """
    samples_per_bit = sample_rate / fps / FRAME_BITS
    out: list[float] = []
    level = 1 if start_level > 0 else -1
    fractional = 0.0

    for bit in bit_stream:
        # Always flip at the start of a cell.
        level = -level
        if bit == "1":
            half = samples_per_bit / 2.0
            # First half.
            n = int(round(fractional + half))
            out.extend([level * amplitude] * n)
            fractional += half - n
            # Mid-cell transition.
            level = -level
            n = int(round(fractional + half))
            out.extend([level * amplitude] * n)
            fractional += half - n
        else:
            n = int(round(fractional + samples_per_bit))
            out.extend([level * amplitude] * n)
            fractional += samples_per_bit - n

    return np.asarray(out, dtype=np.float32)


def generate_run(hours: int, minutes: int, seconds: int, frames: int,
                 *, num_frames: int, sample_rate: int, fps: float,
                 drop_frame: bool = False) -> np.ndarray:
    """Render ``num_frames`` consecutive LTC frames starting at the given TC."""
    h, m, s, f = hours, minutes, seconds, frames
    fps_int = int(round(fps))
    chunks: list[str] = []
    for _ in range(num_frames):
        chunks.append(encode_frame(h, m, s, f, drop_frame=drop_frame))
        f += 1
        if f >= fps_int:
            f = 0
            s += 1
            if s >= 60:
                s = 0
                m += 1
                if m >= 60:
                    m = 0
                    h = (h + 1) % 24
    return bits_to_waveform("".join(chunks), sample_rate=sample_rate, fps=fps)
