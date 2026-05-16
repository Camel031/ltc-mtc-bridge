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


@pytest.mark.parametrize("fps", [24, 25, 30])
def test_decoded_fps_is_stable(fps: int) -> None:
    """Once locked, the decoder's reported fps must not jitter frame-to-frame."""
    sample_rate = 48000
    audio = generate_run(1, 0, 0, 0, num_frames=40,
                         sample_rate=sample_rate, fps=fps)
    received: List[LtcFrame] = []
    decoder = LtcDecoder(sample_rate=sample_rate,
                         on_frame=lambda f: received.append(f))
    block_size = 256
    for i in range(0, audio.size, block_size):
        decoder.process(audio[i:i + block_size])

    # Allow the first handful of frames to settle while the locked rate is
    # being established.
    settled = received[6:]
    assert settled, "not enough frames decoded to evaluate stability"
    rates = {round(f.fps, 3) for f in settled}
    assert rates == {float(fps)}, (
        f"fps was unstable after settle window: saw {rates}, expected {{{fps}.0}}"
    )


def test_encoder_ignores_fps_jitter() -> None:
    """Rate-code fluctuation must not turn continuous TC into Full-Frame spam."""
    from mtc_encoder import MtcEncoder, ShortMessage, SysExMessage

    sent: list = []
    enc = MtcEncoder(send=sent.append)

    # Feed 5 contiguous frames where the reported fps wobbles between 30 and
    # 29.97 — typical of an unstable detector. Continuity by frame number is
    # intact (0..4 with fps_int = 30 in both cases) so we should see exactly
    # one Full-Frame SysEx (the very first), then quarter-frames thereafter.
    fps_sequence = [30.0, 29.97, 30.0, 29.97, 30.0]
    for i, fps in enumerate(fps_sequence):
        enc.feed(hours=1, minutes=0, seconds=0, frames=i,
                 fps=fps, drop_frame=False)

    sysex_count = sum(1 for m in sent if isinstance(m, SysExMessage))
    qf_count = sum(1 for m in sent if isinstance(m, ShortMessage))
    assert sysex_count == 1, f"expected exactly 1 Full-Frame SysEx, got {sysex_count}"
    # 4 continuous frames * 8 quarter-frame pieces each.
    assert qf_count == 32, f"expected 32 quarter-frame messages, got {qf_count}"


def test_encoder_fps_override() -> None:
    """When override is set, the rate code in MTC must reflect the override."""
    from mtc_encoder import MtcEncoder, SysExMessage

    sent: list = []
    enc = MtcEncoder(send=sent.append)
    enc.set_fps_override(25.0)
    enc.feed(hours=2, minutes=0, seconds=0, frames=0,
             fps=30.0, drop_frame=False)  # detector says 30, override says 25

    sysex = [m for m in sent if isinstance(m, SysExMessage)][0]
    # F0 7F 7F 01 01 hh mm ss ff F7 ; hh upper bits = rate code, 25 fps -> 1
    hh = sysex.data[5]
    rate_code = (hh >> 5) & 0x03
    assert rate_code == 1, f"rate code should be 1 (25 fps), got {rate_code}"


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
