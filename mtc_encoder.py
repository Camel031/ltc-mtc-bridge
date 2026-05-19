"""MIDI Timecode (MTC) encoder with cadence-aware Quarter-Frame dispatch.

Design follows ``x42/ltc-tools/jltc2mtc.c`` (the reference LTC->MTC bridge
from the author of libltc, used by Ardour and Mixbus):

- Quarter-Frame messages are the only thing we send during normal
  operation. Each LTC frame produces 4 of the 8 QF pieces, alternating
  low pieces (0-3) and high pieces (4-7); the receiver assembles a
  full TC every two LTC frames at the standard MTC cadence of
  ``fps * 4`` Hz (8.33 ms at 30 fps).
- We never emit Full-Frame SysEx mid-stream. Earlier versions did so
  on TC jumps and at startup, but Full-Frame SysEx forces the receiver
  (grandMA in particular) to pause and re-locate — so a single decoder
  hiccup that triggered Full-Frame would manifest as a 1-2 second
  freeze on the lighting console. The reference C bridge avoids this
  entirely: it just keeps QF flowing regardless of TC continuity, and
  the receiver naturally tracks whatever value it assembles.
- Dispatch uses a background scheduler thread with a cumulative
  ``_next_qf_at`` anchor so QFs stay continuous even when a large
  host audio buffer (MME/DirectSound) delivers several LTC frames in
  a single callback.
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
        # Total number of messages actually pushed to the MIDI port —
        # read by the UI for the stats panel. Single-writer (this
        # thread) so plain int updates are race-free enough.
        self.dispatched_count = 0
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
                self.dispatched_count += 1
            except Exception:
                pass


# ----------------------------------------------------------------------
# Encoder
# ----------------------------------------------------------------------


class MtcEncoder:
    """Quarter-frame MTC generator driven by incoming LTC frames.

    Per the jltc2mtc reference: every LTC frame dispatches 4 of the 8
    QF pieces at evenly-spaced times across the frame interval. Pieces
    0-7 cycle continuously; whatever TC happened to be current when
    piece 0 was queued is the value the receiver assembles after piece
    7 arrives. No Full-Frame SysEx is emitted in this mode — the
    receiver locks on its own once two LTC frames have been
    transmitted, and stays locked as long as QFs keep flowing.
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

        self._fps_override: Optional[float] = None
        self._drop_frame_override: Optional[bool] = None
        self._last_fps: float = 30.0
        # Running anchor for QF dispatch deadlines. Each scheduled QF
        # advances this by the per-piece interval, so even when the audio
        # callback delivers several LTC frames in one go (large host buffer
        # on MME/DirectSound), QFs still leave at proper cadence instead
        # of bursting and then going silent until the next callback.
        self._next_qf_at: Optional[float] = None
        # 8-piece QF cycle counter — matches jltc2mtc's
        # ``next_quarter_frame_to_send`` static. Snapshots the current TC
        # when it wraps back to 0, then sends pieces of that snapshot for
        # the rest of the cycle (2 LTC frames). This guarantees a complete,
        # internally-consistent TC ends up at the receiver every cycle.
        self._next_piece: int = 0
        self._cycle_tc: Optional[_Tc] = None
        self._cycle_rate: int = 0

    def close(self) -> None:
        if self._owns_scheduler:
            self._scheduler.stop()

    @property
    def messages_sent(self) -> int:
        return self._scheduler.dispatched_count

    def reset(self) -> None:
        self._next_qf_at = None
        self._next_piece = 0
        self._cycle_tc = None
        try:
            self._scheduler.clear()
        except Exception:
            pass

    def set_fps_override(self, fps: Optional[float], drop_frame: bool = False) -> None:
        self._fps_override = fps
        self._drop_frame_override = drop_frame if fps is not None else None
        # Don't tear down the QF cycle — that would interrupt the stream
        # the receiver is currently locked to. Just let the rate code in
        # the next piece 7 announce the new rate.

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
        self._dispatch_quarter_frames(cur, rate)

    # ------------------------------------------------------------------

    def _dispatch_quarter_frames(self, cur: _Tc, rate: int) -> None:
        # Snapshot the TC at the start of every 8-piece cycle. For the
        # remaining 7 pieces we reuse this snapshot so the receiver
        # assembles a self-consistent TC — exactly the jltc2mtc behaviour
        # (it copies the SMPTETimecode struct when the counter is 0 and
        # reads from the copy until the cycle finishes).
        period = 1.0 / max(self._last_fps, 1.0)
        qf_interval = period / 4.0
        now = time.perf_counter()

        anchor = self._next_qf_at
        if anchor is None or abs(anchor - now) > 2 * period:
            anchor = now

        for _ in range(4):  # 4 QFs per LTC frame
            if self._next_piece == 0:
                self._cycle_tc = cur
                self._cycle_rate = rate
            assert self._cycle_tc is not None
            data1 = self._piece_byte(self._cycle_tc, self._cycle_rate,
                                     self._next_piece)
            self._scheduler.schedule_at(
                anchor, ShortMessage(status=0xF1, data1=data1),
            )
            anchor += qf_interval
            self._next_piece = (self._next_piece + 1) % 8

        self._next_qf_at = anchor

    @staticmethod
    def _piece_byte(tc: _Tc, rate: int, piece: int) -> int:
        """Encode a single QF piece byte (status 0xF1 takes this as data1)."""
        hh = tc.hours & 0x1F
        if piece == 0:
            value = tc.frames & 0x0F
        elif piece == 1:
            value = (tc.frames >> 4) & 0x01
        elif piece == 2:
            value = tc.seconds & 0x0F
        elif piece == 3:
            value = (tc.seconds >> 4) & 0x03
        elif piece == 4:
            value = tc.minutes & 0x0F
        elif piece == 5:
            value = (tc.minutes >> 4) & 0x03
        elif piece == 6:
            value = hh & 0x0F
        elif piece == 7:
            value = ((hh >> 4) & 0x01) | ((rate & 0x03) << 1)
        else:
            value = 0
        return ((piece & 0x07) << 4) | (value & 0x0F)
