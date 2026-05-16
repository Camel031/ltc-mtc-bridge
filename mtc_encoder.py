"""MIDI Timecode (MTC) encoder.

Emits MTC Quarter-Frame messages (status 0xF1) during normal forward play,
and a Full-Frame SysEx whenever the source jumps (cue / locate).

Quarter-frame pieces are sent four per LTC frame, so the full timecode is
transmitted across two consecutive frames (eight pieces). Each piece is a
single 2-byte MIDI message:

    F1  <piece:3 | nibble:4>

Piece codes:
    0 : frame  low nibble
    1 : frame  high nibble       (bit 0 only)
    2 : second low nibble
    3 : second high nibble       (bits 0..2)
    4 : minute low nibble
    5 : minute high nibble       (bits 0..2)
    6 : hour   low nibble
    7 : hour   high nibble | rate << 1
        rate: 0=24, 1=25, 2=29.97DF, 3=30

The receiver sees timecode advancing in real time after it has collected at
least two full pieces from consecutive frames.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional, Union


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


def _add_frame(tc: _Tc, fps_int: int) -> _Tc:
    f = tc.frames + 1
    s, m, h = tc.seconds, tc.minutes, tc.hours
    if f >= fps_int:
        f = 0
        s += 1
        if s >= 60:
            s = 0
            m += 1
            if m >= 60:
                m = 0
                h = (h + 1) % 24
    return _Tc(h, m, s, f)


def _is_continuous(prev: _Tc, cur: _Tc, fps_int: int) -> bool:
    expected = _add_frame(prev, fps_int)
    return (expected.hours == cur.hours
            and expected.minutes == cur.minutes
            and expected.seconds == cur.seconds
            and expected.frames == cur.frames)


class MtcEncoder:
    """Quarter-frame MTC generator driven by incoming LTC frames.

    If ``fps_override`` is set, that rate is used for both the MTC rate code
    and the continuity check, regardless of what the decoder reports. This is
    the recommended mode for live use: receivers (lighting consoles, DAWs)
    are sensitive to rate changes mid-stream, and the decoder's auto-detect
    can briefly mis-snap when sync drifts.
    """

    def __init__(self, send: Callable[[Message], None]) -> None:
        self._send = send
        self._prev: Optional[_Tc] = None
        self._fps_override: Optional[float] = None
        self._drop_frame_override: Optional[bool] = None

    def reset(self) -> None:
        self._prev = None

    def set_fps_override(self, fps: Optional[float], drop_frame: bool = False) -> None:
        """Lock the encoder to a specific fps. Pass ``None`` to return to auto."""
        self._fps_override = fps
        self._drop_frame_override = drop_frame if fps is not None else None
        self._prev = None  # force a full-frame on the next feed

    def feed(self,
             hours: int, minutes: int, seconds: int, frames: int,
             fps: float, drop_frame: bool) -> None:
        if self._fps_override is not None:
            fps = self._fps_override
            drop_frame = bool(self._drop_frame_override)

        cur = _Tc(hours, minutes, seconds, frames)
        rate = _rate_code(fps, drop_frame)
        fps_int = int(round(fps)) if fps >= 1 else 30

        # Continuity is now defined purely by TC progression, NOT by rate
        # code. A jittery auto-detected fps must not turn into a stream of
        # locate messages — that's what was making MA hop frame to frame.
        if self._prev is None or not _is_continuous(self._prev, cur, fps_int):
            self._send_full_frame(cur, rate)
        else:
            self._send_quarter_frames(self._prev, rate)

        self._prev = cur

    # ------------------------------------------------------------------

    def _send_full_frame(self, tc: _Tc, rate: int) -> None:
        # F0 7F 7F 01 01 hh mm ss ff F7   (hh upper bits hold the rate code)
        hh = ((rate & 0x03) << 5) | (tc.hours & 0x1F)
        payload = bytes((0xF0, 0x7F, 0x7F, 0x01, 0x01,
                         hh,
                         tc.minutes & 0x3F,
                         tc.seconds & 0x3F,
                         tc.frames & 0x1F,
                         0xF7))
        self._send(SysExMessage(payload))

    def _send_quarter_frames(self, tc: _Tc, rate: int) -> None:
        hh = tc.hours & 0x1F
        pieces = (
            (0, tc.frames & 0x0F),
            (1, (tc.frames >> 4) & 0x01),
            (2, tc.seconds & 0x0F),
            (3, (tc.seconds >> 4) & 0x03),
            (4, tc.minutes & 0x0F),
            (5, (tc.minutes >> 4) & 0x03),
            (6, hh & 0x0F),
            (7, ((hh >> 4) & 0x01) | ((rate & 0x03) << 1)),
        )
        for piece, nibble in pieces:
            data1 = ((piece & 0x07) << 4) | (nibble & 0x0F)
            self._send(ShortMessage(status=0xF1, data1=data1))
