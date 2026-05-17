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


class FakeScheduler:
    """Records every scheduled (deadline, message) and treats clear() as a
    no-op against the historical log — i.e. simulates messages already
    dispatched by a real worker thread before the encoder cancels future
    pending items."""

    def __init__(self) -> None:
        self.scheduled: list = []  # full history; never cleared

    def schedule_at(self, deadline: float, message) -> None:
        self.scheduled.append((deadline, message))

    def clear(self) -> None:
        # Real scheduler drops only items not yet sent; for these tests we
        # assume scheduled items have already left.
        pass

    def stop(self) -> None:
        pass


def test_encoder_never_sends_sysex_in_qf_mode() -> None:
    """No Full-Frame SysEx should ever be emitted, even on big TC jumps.

    Full-Frame forces receivers to re-locate, momentarily pausing playback.
    The reference jltc2mtc bridge avoids this entirely; we do the same.
    """
    from mtc_encoder import MtcEncoder, ShortMessage, SysExMessage

    sched = FakeScheduler()
    enc = MtcEncoder(send=lambda _m: None, scheduler=sched)

    enc.feed(0, 0, 0, 0, fps=30.0, drop_frame=False)           # startup
    enc.feed(0, 0, 0, 1, fps=30.0, drop_frame=False)           # continuous
    enc.feed(0, 0, 0, 5, fps=30.0, drop_frame=False)           # small dropout
    enc.feed(0, 0, 10, 0, fps=30.0, drop_frame=False)          # big forward jump
    enc.feed(1, 0, 0, 0, fps=30.0, drop_frame=False)           # huge jump
    enc.feed(0, 30, 0, 0, fps=30.0, drop_frame=False)          # backward locate

    sysex_count = sum(1 for _, m in sched.scheduled if isinstance(m, SysExMessage))
    qf_count = sum(1 for _, m in sched.scheduled if isinstance(m, ShortMessage))
    assert sysex_count == 0, (
        f"QF mode must not emit any Full-Frame SysEx; saw {sysex_count}"
    )
    assert qf_count == 6 * 4  # 6 feeds * 4 QF per feed


def test_encoder_qf_cadence_is_spread_over_frame() -> None:
    """4 QFs per feed must be scheduled across one frame interval, not bursted."""
    from mtc_encoder import MtcEncoder, ShortMessage

    sched = FakeScheduler()
    enc = MtcEncoder(send=lambda _m: None, scheduler=sched)

    enc.feed(0, 0, 0, 1, fps=30.0, drop_frame=False)

    qf_entries = [(d, m) for d, m in sched.scheduled if isinstance(m, ShortMessage)]
    assert len(qf_entries) == 4
    deadlines = [d for d, _ in qf_entries]
    span = max(deadlines) - min(deadlines)
    period = 1.0 / 30.0
    expected_span = period * 3 / 4  # 4 pieces -> 3 intervals of (period/4)
    assert abs(span - expected_span) < 1e-6


def test_encoder_qf_cycles_through_all_pieces() -> None:
    """The 8-piece counter must cycle 0..7 contiguously across LTC frames."""
    from mtc_encoder import MtcEncoder, ShortMessage

    sched = FakeScheduler()
    enc = MtcEncoder(send=lambda _m: None, scheduler=sched)

    for frame_num in range(4):  # 4 feeds * 4 QF = 16 pieces = 2 full cycles
        enc.feed(0, 0, 0, frame_num, fps=30.0, drop_frame=False)

    pieces = [((m.data1 >> 4) & 0x07)
              for _, m in sched.scheduled if isinstance(m, ShortMessage)]
    assert pieces == [0, 1, 2, 3, 4, 5, 6, 7, 0, 1, 2, 3, 4, 5, 6, 7]


def test_encoder_snapshots_tc_at_cycle_start() -> None:
    """Mid-cycle TC changes must not leak into pieces of the current cycle.

    The receiver assembles one TC value from each 8-piece cycle; if the
    encoder updates that value mid-cycle, the assembled TC would be
    self-inconsistent (low nibbles from one frame, high from another).
    """
    from mtc_encoder import MtcEncoder, ShortMessage

    sched = FakeScheduler()
    enc = MtcEncoder(send=lambda _m: None, scheduler=sched)

    # Feed 1: pieces 0-3 of TC = (1, 30, 45, 7)
    enc.feed(1, 30, 45, 7, fps=30.0, drop_frame=False)
    # Feed 2: pieces 4-7 of THE SAME snapshot, even though we pass new TC
    enc.feed(2, 40, 50, 12, fps=30.0, drop_frame=False)

    pieces = [m.data1 for _, m in sched.scheduled if isinstance(m, ShortMessage)]
    # piece 0 low nibble = frames LSB = 7 & 0x0F = 7
    assert (pieces[0] & 0x0F) == 7
    # piece 2 low nibble = seconds LSB = 45 & 0x0F = 13
    assert (pieces[2] & 0x0F) == 13
    # piece 4 low nibble = minutes LSB of *snapshot* = 30 & 0x0F = 14,
    # NOT the new feed's 40 & 0x0F = 8
    assert (pieces[4] & 0x0F) == 14, (
        f"piece 4 leaked the second feed's TC into the running cycle; "
        f"got {pieces[4] & 0x0F}, expected 14"
    )


def test_encoder_cadence_continues_across_burst_of_feeds() -> None:
    """Three feeds in one tight call (e.g. one large MME audio block) must
    still produce a continuous QF stream with no big gaps."""
    from mtc_encoder import MtcEncoder, ShortMessage

    sched = FakeScheduler()
    enc = MtcEncoder(send=lambda _m: None, scheduler=sched)

    enc.feed(0, 0, 0, 1, fps=30.0, drop_frame=False)
    enc.feed(0, 0, 0, 2, fps=30.0, drop_frame=False)
    enc.feed(0, 0, 0, 3, fps=30.0, drop_frame=False)

    qf_deadlines = sorted(
        d for d, m in sched.scheduled if isinstance(m, ShortMessage)
    )
    assert len(qf_deadlines) == 12  # 3 feeds * 4 QF
    period = 1.0 / 30.0
    qf_interval = period / 4.0
    gaps = [qf_deadlines[i + 1] - qf_deadlines[i]
            for i in range(len(qf_deadlines) - 1)]
    max_gap = max(gaps)
    assert max_gap < qf_interval * 1.5, (
        f"max gap between scheduled QFs was {max_gap*1000:.3f} ms, "
        f"expected <= {(qf_interval*1.5)*1000:.3f} ms"
    )


def test_encoder_fps_override_sets_rate_code_in_piece_7() -> None:
    """When override is set, piece 7's rate-code bits must match the override."""
    from mtc_encoder import MtcEncoder, ShortMessage

    sched = FakeScheduler()
    enc = MtcEncoder(send=lambda _m: None, scheduler=sched)
    enc.set_fps_override(25.0)

    # Need to feed enough frames to dispatch through piece 7.
    for f in range(2):
        enc.feed(hours=2, minutes=0, seconds=0, frames=f,
                 fps=30.0, drop_frame=False)  # detector says 30, override 25

    piece_7_msgs = [m for _, m in sched.scheduled
                    if isinstance(m, ShortMessage) and ((m.data1 >> 4) & 0x07) == 7]
    assert piece_7_msgs, "expected at least one piece-7 QF message"
    nibble = piece_7_msgs[0].data1 & 0x0F
    rate_code = (nibble >> 1) & 0x03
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
