"""End-to-end test: synthesise LTC -> decode -> verify timecodes are correct."""

from __future__ import annotations

from typing import List

import numpy as np
import pytest

from ltc_decoder import LtcDecoder, LtcFrame
from ltc_generator import generate_run


@pytest.mark.parametrize("fps", [24, 25, 30])
def test_decoder_roundtrip(fps: int) -> None:
    sample_rate = 48000
    start = (1, 23, 45, 10)  # 01:23:45:10
    num_frames = 20

    audio = generate_run(*start, num_frames=num_frames,
                         sample_rate=sample_rate, fps=fps)

    received: List[LtcFrame] = []
    decoder = LtcDecoder(sample_rate=sample_rate,
                         on_frame=lambda f: received.append(f))

    # Feed in realistic block sizes.
    block_size = 256
    for i in range(0, audio.size, block_size):
        decoder.process(audio[i:i + block_size])

    # Allow for the first frame being missed while the decoder syncs.
    assert len(received) >= num_frames - 2, (
        f"only decoded {len(received)} frames out of {num_frames}"
    )

    # Verify monotonic progression starting from somewhere within the expected
    # window.
    h0, m0, s0, f0 = start
    expected = []
    h, m, s, f = h0, m0, s0, f0
    for _ in range(num_frames):
        expected.append((h, m, s, f))
        f += 1
        if f >= fps:
            f = 0
            s += 1
            if s >= 60:
                s = 0
                m += 1

    decoded = [(r.hours, r.minutes, r.seconds, r.frames) for r in received]
    # The decoded sequence should be a contiguous slice of `expected`.
    first = decoded[0]
    assert first in expected, f"first decoded frame {first} not in expected stream"
    idx = expected.index(first)
    matching = expected[idx:idx + len(decoded)]
    assert decoded == matching, (
        f"decoded sequence diverged:\n  got     : {decoded}\n  expected: {matching}"
    )

    # Frame-rate detection should land on the requested rate (within snap).
    assert abs(received[-1].fps - fps) < 0.05


def test_silence_does_not_crash() -> None:
    decoder = LtcDecoder(sample_rate=48000, on_frame=lambda f: None)
    decoder.process(np.zeros(1024, dtype=np.float32))
    decoder.process(np.zeros(4096, dtype=np.float32))


def test_reverse_playback_detected() -> None:
    sample_rate = 48000
    audio = generate_run(2, 0, 0, 0, num_frames=20,
                         sample_rate=sample_rate, fps=30)
    reversed_audio = audio[::-1].copy()

    received: List[LtcFrame] = []
    decoder = LtcDecoder(sample_rate=sample_rate,
                         on_frame=lambda f: received.append(f))
    block_size = 256
    for i in range(0, reversed_audio.size, block_size):
        decoder.process(reversed_audio[i:i + block_size])

    assert received, "no frames decoded from reversed audio"
    assert any(f.reverse for f in received), (
        "expected at least one frame to be flagged as reverse"
    )
