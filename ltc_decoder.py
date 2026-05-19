"""Real-time LTC (Linear Timecode) decoder.

Decodes SMPTE LTC from a mono audio stream using biphase mark coding.
Auto-detects frame rate (24/25/29.97/30) from the inter-frame interval.

Frame layout (80 bits, transmitted LSB-first within each field):
    bits  0-3   : units of frames     (BCD)
    bits  4-7   : user bits 1
    bits  8-9   : tens of frames      (BCD)
    bit  10     : drop-frame flag
    bit  11     : color-frame flag
    bits 12-15  : user bits 2
    bits 16-19  : units of seconds
    bits 20-23  : user bits 3
    bits 24-26  : tens of seconds
    bit  27     : polarity correction bit (or BGF0 in 25 fps)
    bits 28-31  : user bits 4
    bits 32-35  : units of minutes
    bits 36-39  : user bits 5
    bits 40-42  : tens of minutes
    bit  43     : BGF0 (or polarity in 25 fps)
    bits 44-47  : user bits 6
    bits 48-51  : units of hours
    bits 52-55  : user bits 7
    bits 56-57  : tens of hours
    bit  58     : BGF1
    bit  59     : BGF2
    bits 60-63  : user bits 8
    bits 64-79  : sync word 0011 1111 1111 1101 (0x3FFD, big-endian over the wire)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np


SYNC_WORD = "0011111111111101"  # 16-bit sync, big-endian on the wire
SYNC_WORD_REV = SYNC_WORD[::-1]
FRAME_BITS = 80


@dataclass
class LtcFrame:
    hours: int
    minutes: int
    seconds: int
    frames: int
    drop_frame: bool
    reverse: bool
    fps: float  # detected nominal frame rate (24, 25, 29.97, 30)

    def __str__(self) -> str:
        sep = ";" if self.drop_frame else ":"
        return f"{self.hours:02d}:{self.minutes:02d}:{self.seconds:02d}{sep}{self.frames:02d}"


def _bcd(bits: str) -> int:
    """Convert a bit string transmitted LSB-first into its BCD integer value."""
    value = 0
    for i, b in enumerate(bits):
        if b == "1":
            value |= 1 << i
    return value


_STANDARD_FPS = (23.976, 24.0, 25.0, 29.97, 30.0)


def _snap_fps(raw: float) -> float:
    """Snap a raw rate (Hz) to the nearest standard SMPTE frame rate."""
    return min(_STANDARD_FPS, key=lambda c: abs(c - raw))


def _decode_frame(bits: str, reverse: bool, fps: float) -> Optional[LtcFrame]:
    if len(bits) != FRAME_BITS:
        return None
    try:
        frame_units = _bcd(bits[0:4])
        frame_tens = _bcd(bits[8:10])
        drop_frame = bits[10] == "1"
        sec_units = _bcd(bits[16:20])
        sec_tens = _bcd(bits[24:27])
        min_units = _bcd(bits[32:36])
        min_tens = _bcd(bits[40:43])
        hr_units = _bcd(bits[48:52])
        hr_tens = _bcd(bits[56:58])

        frames = frame_tens * 10 + frame_units
        seconds = sec_tens * 10 + sec_units
        minutes = min_tens * 10 + min_units
        hours = hr_tens * 10 + hr_units

        if not (0 <= frames < 40 and 0 <= seconds < 60
                and 0 <= minutes < 60 and 0 <= hours < 24):
            return None

        return LtcFrame(hours, minutes, seconds, frames,
                        drop_frame, reverse, fps)
    except (ValueError, IndexError):
        return None


class LtcDecoder:
    """Streaming LTC decoder.

    Feed mono float32 audio blocks via ``process(block)``; whenever a complete
    frame is decoded, ``on_frame(frame)`` is invoked.
    """

    def __init__(self,
                 sample_rate: int,
                 on_frame: Callable[[LtcFrame], None]) -> None:
        self.sample_rate = sample_rate
        self.on_frame = on_frame

        # Edge-detection state carried across blocks.
        self._prev_sample = 0.0
        self._samples_since_edge = 0

        # Global sample counter for sample-accurate frame timing.
        self._global_sample = 0
        # Position (in global samples) of the edge that completed the most
        # recent sync word — i.e. when the previous frame "fired".
        self._last_frame_sample: Optional[int] = None
        # Rolling window of recent frame intervals (samples) for fps snap.
        self._recent_intervals: list[int] = []
        # Whatever fps we last reported — held until a new estimate is
        # confident enough to replace it.
        self._fps_locked: float = 30.0

        # Bit-cell width estimate (in samples). A full bit is one long pulse or
        # two short pulses. We track the *short* pulse width and call any
        # interval longer than ~1.5x that a "long" pulse.
        self._short_avg: Optional[float] = None
        self._short_avg_alpha = 0.05  # smoothing factor

        # Half-bit accumulator: when a "1" arrives, we need a second short
        # pulse to count as one bit.
        self._pending_half = False

        # Rolling 80-bit window so we can resync on the trailing sync word.
        self._bit_window = ""

        # Total LTC frames successfully decoded — read by the UI stats panel.
        self.frame_count = 0

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def process(self, block: np.ndarray) -> None:
        if block.ndim > 1:
            block = block[:, 0]
        block = block.astype(np.float32, copy=False)

        # Build a contiguous signed signal so zero-crossings work cleanly.
        # Use a tiny hysteresis based on local RMS to suppress noise crossings.
        rms = float(np.sqrt(np.mean(block * block))) if block.size else 0.0
        if rms < 1e-5:
            # Silence — advance counters and bail out.
            self._samples_since_edge += block.size
            self._global_sample += block.size
            return

        block_start = self._global_sample

        threshold = max(rms * 0.25, 1e-4)

        prev = self._prev_sample
        # Vectorised sign array with hysteresis: anything inside ±threshold
        # keeps the previous sign, otherwise we adopt the new sign.
        signs = np.zeros(block.size, dtype=np.int8)
        cur_sign = 1 if prev >= 0 else -1
        # Numpy can't do stateful hysteresis trivially; loop is fine for
        # typical audio block sizes (a few hundred samples).
        for i, s in enumerate(block):
            if s > threshold:
                cur_sign = 1
            elif s < -threshold:
                cur_sign = -1
            signs[i] = cur_sign

        # Find sign-change indices (zero crossings).
        prev_signs = np.empty_like(signs)
        prev_signs[0] = 1 if prev >= 0 else -1
        prev_signs[1:] = signs[:-1]
        edges = np.flatnonzero(signs != prev_signs)

        last_edge_in_block = -1
        for idx in edges:
            idx = int(idx)
            if last_edge_in_block < 0:
                interval = self._samples_since_edge + idx
            else:
                interval = idx - last_edge_in_block
            last_edge_in_block = idx
            self._handle_edge(interval, block_start + idx)

        # Account for samples after the final edge in this block.
        if last_edge_in_block >= 0:
            self._samples_since_edge = block.size - last_edge_in_block
        else:
            self._samples_since_edge += block.size
        self._global_sample += block.size

        self._prev_sample = float(block[-1])

    # ------------------------------------------------------------------
    # Bit-level processing
    # ------------------------------------------------------------------

    def _handle_edge(self, interval_samples: int, sample_pos: int) -> None:
        if interval_samples <= 1:
            return  # spurious chatter

        # Auto-calibrate the short-pulse width. LTC at 30 fps has
        # 80 bits/frame * 2 transitions per "1" = 160 transitions/sec max.
        # That puts short-pulse intervals in the range
        # sample_rate / (fps * 80 * 2) samples.
        if self._short_avg is None:
            # Seed with the assumption that the first interval is plausible.
            self._short_avg = float(interval_samples)
        else:
            # Update only with values close to the running short estimate so
            # long pulses don't poison the average.
            if interval_samples < self._short_avg * 1.5:
                a = self._short_avg_alpha
                self._short_avg = (1 - a) * self._short_avg + a * interval_samples

        short = self._short_avg
        # Classify: < 1.5x short = short pulse, else long pulse.
        if interval_samples < short * 1.5:
            # Half of a "1" bit.
            if self._pending_half:
                self._push_bit("1", sample_pos)
                self._pending_half = False
            else:
                self._pending_half = True
        else:
            # Long pulse = a "0" bit. Any half-bit in progress is noise.
            self._pending_half = False
            self._push_bit("0", sample_pos)

    def _push_bit(self, bit: str, sample_pos: int) -> None:
        self._bit_window += bit
        if len(self._bit_window) > FRAME_BITS:
            self._bit_window = self._bit_window[-FRAME_BITS:]

        if len(self._bit_window) < FRAME_BITS:
            return

        tail = self._bit_window[-16:]
        if tail == SYNC_WORD:
            reverse = False
        elif tail == SYNC_WORD_REV:
            reverse = True
        else:
            return

        # Sample-accurate fps: distance to the previous sync completion.
        fps = self._update_fps(sample_pos)
        self._last_frame_sample = sample_pos

        if reverse:
            # Window layout in reverse mode: [data of prev frame, in reversed
            # bit order (64)][reverse-sync of next frame (16)]. Unreverse the
            # data and synthesise the sync so _decode_frame sees a normal
            # wire-order frame.
            data = self._bit_window[:64][::-1]
            frame_bits = data + SYNC_WORD
        else:
            frame_bits = self._bit_window
        frame = _decode_frame(frame_bits, reverse, fps)
        if frame is not None:
            self.frame_count += 1
            self.on_frame(frame)

    def _update_fps(self, sample_pos: int) -> float:
        """Refresh the locked fps based on the latest inter-frame sample interval."""
        if self._last_frame_sample is None:
            return self._fps_locked

        interval = sample_pos - self._last_frame_sample
        if interval <= 0:
            return self._fps_locked

        # Keep up to the last 5 inter-frame intervals and use the median to
        # reject the occasional outlier (xrun, scheduling hiccup).
        self._recent_intervals.append(interval)
        if len(self._recent_intervals) > 5:
            self._recent_intervals.pop(0)
        sorted_intervals = sorted(self._recent_intervals)
        median = sorted_intervals[len(sorted_intervals) // 2]
        raw = self.sample_rate / median

        snapped = _snap_fps(raw)
        # Hysteresis: only switch off the currently locked rate if the new
        # estimate is consistent (3+ samples agree).
        if snapped != self._fps_locked:
            recent_snaps = [_snap_fps(self.sample_rate / i)
                            for i in self._recent_intervals[-3:]]
            if len(recent_snaps) >= 3 and all(s == snapped for s in recent_snaps):
                self._fps_locked = snapped
        return self._fps_locked

