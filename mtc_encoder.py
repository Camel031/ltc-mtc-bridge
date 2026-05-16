"""MIDI Timecode (MTC) encoder with cadence-aware Quarter-Frame dispatch.

Quarter-Frame messages must arrive at the receiver as a steady stream — the
receiver's MTC clock interpolates between them, and any gap longer than
~1 frame interval is interpreted as "transport stopped". The original
implementation sent all 8 QF pieces in a burst whenever a new LTC frame
arrived, then left a ~33 ms silence until the next LTC frame; receivers
like grandMA saw that silence as a stall.

This version uses a background scheduler thread to dispatch QFs at the
standard cadence: 4 pieces per LTC frame, evenly spaced. A complete TC
takes 2 frames to transmit (low nibbles in frame N, high nibbles in
frame N+1), which is the MTC spec — so the QF stream is uninterrupted
at 4*fps Hz and the receiver's clock stays locked.

Full-Frame SysEx is reserved for actual jumps (rewind, locate, big gap);
small forward gaps (decoder dropouts of 2-5 frames) keep using QF so the
receiver doesn't have to re-locate over what is essentially a glitch.
"""

from __future__ import annotations

import heapq
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional, Union

try:
    import winmidi  # type: ignore
except (ImportError, OSError):
    winmidi = None  # type: ignore[assignment]


RATE_CODE = {
    24.0: 0,
    23.976: 0,
    25.0: 1,
    29.97: 2,
    30.0: 3,
}

# Forward TC gap (in frames) that we still treat as "continuous play".
# Anything bigger is treated as a locate and triggers a Full-Frame SysEx.
# We're permissive on purpose: decoder dropouts of even 10-20 frames are
# better handled by letting the receiver's TC display "skip" than by
# firing a locate (which makes the receiver pause to reseek).
JUMP_THRESHOLD_FRAMES = 30


@dataclass
class ShortMessage:
    """A 1- to 3-byte MIDI message: status [+ data1 [+ data2]]."""
    status: int
    data1: int = 0
    data2: int = 0


@dataclass
class SysExMessage:
    """A SysEx message; ``data`` is the full payload including F0 and F7."""
    data: bytes


Message = Union[ShortMessage, SysExMessage]


def _rate_code(fps: float, drop_frame: bool) -> int:
    if drop_frame:
        return 2
    key = min(RATE_CODE.keys(), key=lambda k: abs(k - fps))
    return RATE_CODE[key]


@dataclass
class _Tc:
    hours: int
    minutes: int
    seconds: int
    frames: int


def _frame_number(tc: _Tc, fps_int: int) -> int:
    return ((tc.hours * 60 + tc.minutes) * 60 + tc.seconds) * fps_int + tc.frames


def _frame_diff(prev: _Tc, cur: _Tc, fps_int: int) -> int:
    return _frame_number(cur, fps_int) - _frame_number(prev, fps_int)


# ----------------------------------------------------------------------
# Background scheduler — dispatches MIDI messages at scheduled wall-clock
# times so QF cadence is preserved across LTC frame boundaries.
# ----------------------------------------------------------------------


class QfScheduler:
    """Thread-safe MIDI dispatcher with per-message deadlines."""

    def __init__(self, send_fn: Callable[[Message], None]) -> None:
        self._send = send_fn
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._heap: list = []
        self._seq = 0
        self._stop = False
        self._restore_timer: Optional[Callable[[], int]] = None
        if winmidi is not None:
            try:
                self._restore_timer = winmidi.begin_high_resolution_timer(1)
            except Exception:
                self._restore_timer = None
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="MtcQfScheduler",
        )
        self._thread.start()

    def schedule_at(self, deadline_perf: float, message: Message) -> None:
        with self._cv:
            heapq.heappush(self._heap, (deadline_perf, self._seq, message))
            self._seq += 1
            self._cv.notify()

    def clear(self) -> None:
        with self._cv:
            self._heap.clear()
            self._cv.notify()

    def stop(self) -> None:
        with self._cv:
            self._stop = True
            self._heap.clear()
            self._cv.notify_all()
        self._thread.join(timeout=2.0)
        if self._restore_timer is not None:
            try:
                self._restore_timer()
            except Exception:
                pass
            self._restore_timer = None

    def _run(self) -> None:
        while True:
            with self._cv:
                while not self._stop and not self._heap:
                    self._cv.wait()
                if self._stop:
                    return
                deadline, _, msg = self._heap[0]
                now = time.perf_counter()
                wait = deadline - now
                if wait > 0:
                    self._cv.wait(timeout=wait)
                    continue
                heapq.heappop(self._heap)
            # Send outside the lock so a slow MIDI driver can't block schedules.
            try:
                self._send(msg)
            except Exception:
                pass


# ----------------------------------------------------------------------
# Encoder
# ----------------------------------------------------------------------


class MtcEncoder:
    """Quarter-frame MTC generator driven by incoming LTC frames.

    For each LTC frame the encoder dispatches 4 of the 8 QF pieces (low
    nibbles in even cycles, high nibbles in odd cycles) at evenly-spaced
    times through the frame interval. Full-Frame SysEx is sent only for
    real jumps; small forward gaps stay in QF mode so a one-frame decoder
    miss doesn't make the receiver re-locate.
    """

    def __init__(self,
                 send: Callable[[Message], None],
                 scheduler: Optional[QfScheduler] = None) -> None:
        if scheduler is None:
            self._scheduler = QfScheduler(send)
            self._owns_scheduler = True
        else:
            self._scheduler = scheduler
            self._owns_scheduler = False

        self._prev: Optional[_Tc] = None
        self._fps_override: Optional[float] = None
        self._drop_frame_override: Optional[bool] = None
        self._last_fps: float = 30.0
        # Running anchor for QF dispatch deadlines. Each scheduled QF
        # advances this by the per-piece interval, so even when the audio
        # callback delivers several LTC frames in one go (large host buffer
        # on MME/DirectSound), QFs still leave at proper cadence instead
        # of bursting and then going silent until the next callback.
        self._next_qf_at: Optional[float] = None
        # TC whose high pieces (4-7) are owed on the next continuous feed.
        # Each LTC frame contributes 4 of the 8 pieces (MTC spec cadence),
        # alternating low pieces (0-3) and high pieces (4-7).
        self._qf_pending_high: Optional[_Tc] = None

    def close(self) -> None:
        if self._owns_scheduler:
            self._scheduler.stop()

    def reset(self) -> None:
        self._prev = None
        self._next_qf_at = None
        self._qf_pending_high = None
        try:
            self._scheduler.clear()
        except Exception:
            pass

    def set_fps_override(self, fps: Optional[float], drop_frame: bool = False) -> None:
        self._fps_override = fps
        self._drop_frame_override = drop_frame if fps is not None else None
        self._prev = None
        self._next_qf_at = None
        self._qf_pending_high = None
        try:
            self._scheduler.clear()
        except Exception:
            pass

    def feed(self,
             hours: int, minutes: int, seconds: int, frames: int,
             fps: float, drop_frame: bool) -> None:
        if self._fps_override is not None:
            fps = self._fps_override
            drop_frame = bool(self._drop_frame_override)
        if fps > 0:
            self._last_fps = fps

        cur = _Tc(hours, minutes, seconds, frames)
        rate = _rate_code(fps, drop_frame)
        fps_int = int(round(fps)) if fps >= 1 else 30

        if self._prev is None:
            self._send_full_frame_now(cur, rate)
        else:
            diff = _frame_diff(self._prev, cur, fps_int)
            if 1 <= diff <= JUMP_THRESHOLD_FRAMES:
                self._dispatch_quarter_frames(cur, rate)
            else:
                self._send_full_frame_now(cur, rate)

        self._prev = cur

    # ------------------------------------------------------------------

    def _send_full_frame_now(self, tc: _Tc, rate: int) -> None:
        # Cancel any QF still in flight — they refer to a TC the receiver
        # is about to be told to forget.
        self._scheduler.clear()
        self._next_qf_at = None
        self._qf_pending_high = None
        hh = ((rate & 0x03) << 5) | (tc.hours & 0x1F)
        payload = bytes((0xF0, 0x7F, 0x7F, 0x01, 0x01,
                         hh,
                         tc.minutes & 0x3F,
                         tc.seconds & 0x3F,
                         tc.frames & 0x1F,
                         0xF7))
        self._scheduler.schedule_at(time.perf_counter(), SysExMessage(payload))

    def _dispatch_quarter_frames(self, cur: _Tc, rate: int) -> None:
        # MTC spec cadence: 4 of the 8 QF pieces per LTC frame, evenly
        # spread across the frame interval. Pieces 0-3 (low nibbles of
        # frame and seconds) go out on one frame; pieces 4-7 (high
        # nibbles of seconds, minutes, hours, and the rate code) go out
        # on the next. A receiver assembles a full TC every two LTC
        # frames — that's the cadence its MTC clock is built around, so
        # we honour it instead of sending all 8 pieces at 2x rate.
        if self._qf_pending_high is not None:
            tc_to_send = self._qf_pending_high
            pieces = self._high_pieces(tc_to_send, rate)
            self._qf_pending_high = None
        else:
            pieces = self._low_pieces(cur)
            self._qf_pending_high = cur

        period = 1.0 / max(self._last_fps, 1.0)
        qf_interval = period / 4.0  # 4 pieces over one frame interval
        now = time.perf_counter()

        # Re-anchor when we're far off (start-up, post-locate, long pause).
        # Otherwise carry on from where the previous batch ended so each
        # piece lands exactly qf_interval after the last one — even if the
        # audio callback delivered several LTC frames at once.
        anchor = self._next_qf_at
        if anchor is None or abs(anchor - now) > 2 * period:
            anchor = now

        for piece, nibble in pieces:
            data1 = ((piece & 0x07) << 4) | (nibble & 0x0F)
            self._scheduler.schedule_at(
                anchor, ShortMessage(status=0xF1, data1=data1),
            )
            anchor += qf_interval
        self._next_qf_at = anchor

    @staticmethod
    def _low_pieces(tc: _Tc) -> tuple:
        return (
            (0, tc.frames & 0x0F),
            (1, (tc.frames >> 4) & 0x01),
            (2, tc.seconds & 0x0F),
            (3, (tc.seconds >> 4) & 0x03),
        )

    @staticmethod
    def _high_pieces(tc: _Tc, rate: int) -> tuple:
        hh = tc.hours & 0x1F
        return (
            (4, tc.minutes & 0x0F),
            (5, (tc.minutes >> 4) & 0x03),
            (6, hh & 0x0F),
            (7, ((hh >> 4) & 0x01) | ((rate & 0x03) << 1)),
        )
