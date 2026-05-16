"""Tiny Windows MIDI output wrapper using winmm.dll via ctypes.

Replaces python-rtmidi / mido for our narrow use case: enumerate output
ports, open one, send short messages (Quarter-Frame) and SysEx (Full-Frame).
No compiler required, works on any CPython 3.10+.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import List, Optional


_winmm = ctypes.WinDLL("winmm")

MMSYSERR_NOERROR = 0
MAXPNAMELEN = 32

CALLBACK_NULL = 0

MHDR_DONE = 0x00000001


class MIDIOUTCAPS(ctypes.Structure):
    _fields_ = [
        ("wMid", wintypes.WORD),
        ("wPid", wintypes.WORD),
        ("vDriverVersion", wintypes.DWORD),
        ("szPname", ctypes.c_wchar * MAXPNAMELEN),
        ("wTechnology", wintypes.WORD),
        ("wVoices", wintypes.WORD),
        ("wNotes", wintypes.WORD),
        ("wChannelMask", wintypes.WORD),
        ("dwSupport", wintypes.DWORD),
    ]


class MIDIHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_char_p),
        ("dwBufferLength", wintypes.DWORD),
        ("dwBytesRecorded", wintypes.DWORD),
        ("dwUser", ctypes.c_void_p),
        ("dwFlags", wintypes.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_void_p),
        ("dwOffset", wintypes.DWORD),
        ("dwReserved", ctypes.c_void_p * 8),
    ]


HMIDIOUT = wintypes.HANDLE

# Function prototypes.
_winmm.midiOutGetNumDevs.restype = wintypes.UINT

_winmm.midiOutGetDevCapsW.argtypes = [
    ctypes.c_void_p, ctypes.POINTER(MIDIOUTCAPS), wintypes.UINT,
]
_winmm.midiOutGetDevCapsW.restype = wintypes.UINT

_winmm.midiOutOpen.argtypes = [
    ctypes.POINTER(HMIDIOUT), wintypes.UINT,
    ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
]
_winmm.midiOutOpen.restype = wintypes.UINT

_winmm.midiOutClose.argtypes = [HMIDIOUT]
_winmm.midiOutClose.restype = wintypes.UINT

_winmm.midiOutReset.argtypes = [HMIDIOUT]
_winmm.midiOutReset.restype = wintypes.UINT

_winmm.midiOutShortMsg.argtypes = [HMIDIOUT, wintypes.DWORD]
_winmm.midiOutShortMsg.restype = wintypes.UINT

_winmm.midiOutPrepareHeader.argtypes = [
    HMIDIOUT, ctypes.POINTER(MIDIHDR), wintypes.UINT,
]
_winmm.midiOutPrepareHeader.restype = wintypes.UINT

_winmm.midiOutUnprepareHeader.argtypes = [
    HMIDIOUT, ctypes.POINTER(MIDIHDR), wintypes.UINT,
]
_winmm.midiOutUnprepareHeader.restype = wintypes.UINT

_winmm.midiOutLongMsg.argtypes = [
    HMIDIOUT, ctypes.POINTER(MIDIHDR), wintypes.UINT,
]
_winmm.midiOutLongMsg.restype = wintypes.UINT

_winmm.midiOutGetErrorTextW.argtypes = [
    wintypes.UINT, ctypes.c_wchar_p, wintypes.UINT,
]
_winmm.midiOutGetErrorTextW.restype = wintypes.UINT

# Windows multimedia timer period — lets sleep/wait calls return at ~1 ms
# granularity instead of the default ~15.6 ms scheduler tick.
_winmm.timeBeginPeriod.argtypes = [wintypes.UINT]
_winmm.timeBeginPeriod.restype = wintypes.UINT
_winmm.timeEndPeriod.argtypes = [wintypes.UINT]
_winmm.timeEndPeriod.restype = wintypes.UINT


def begin_high_resolution_timer(period_ms: int = 1) -> "ctypes._FuncPointer":
    """Bump the system timer resolution; returns a callable that undoes it."""
    _winmm.timeBeginPeriod(period_ms)
    return lambda: _winmm.timeEndPeriod(period_ms)


class MidiError(IOError):
    """winmm.dll returned a non-zero status."""


def _check(rc: int, context: str) -> None:
    if rc == MMSYSERR_NOERROR:
        return
    buf = ctypes.create_unicode_buffer(256)
    _winmm.midiOutGetErrorTextW(rc, buf, 256)
    raise MidiError(f"{context} failed (code {rc}): {buf.value}")


def get_output_names() -> List[str]:
    """Enumerate available MIDI output devices."""
    count = _winmm.midiOutGetNumDevs()
    names: List[str] = []
    caps = MIDIOUTCAPS()
    for i in range(count):
        rc = _winmm.midiOutGetDevCapsW(
            ctypes.c_void_p(i), ctypes.byref(caps), ctypes.sizeof(caps),
        )
        if rc == MMSYSERR_NOERROR:
            names.append(caps.szPname)
        else:
            names.append(f"<device {i} unavailable>")
    return names


class MidiOut:
    """Open MIDI output port. Send 3-byte messages or SysEx."""

    def __init__(self, device_index: int) -> None:
        self._handle = HMIDIOUT()
        rc = _winmm.midiOutOpen(
            ctypes.byref(self._handle), device_index,
            None, None, CALLBACK_NULL,
        )
        _check(rc, f"midiOutOpen(device={device_index})")
        # Hold onto pending SysEx headers until winmm marks them done.
        self._pending: list[MIDIHDR] = []

    def close(self) -> None:
        if not self._handle:
            return
        _winmm.midiOutReset(self._handle)
        # Unprepare any leftover headers so we don't leak them.
        for hdr in list(self._pending):
            _winmm.midiOutUnprepareHeader(
                self._handle, ctypes.byref(hdr), ctypes.sizeof(hdr),
            )
        self._pending.clear()
        _winmm.midiOutClose(self._handle)
        self._handle = HMIDIOUT()

    # ------------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------------

    def send_short(self, status: int, data1: int = 0, data2: int = 0) -> None:
        """Send a 1- to 3-byte channel-voice or system common message."""
        if not self._handle:
            raise MidiError("port is closed")
        msg = (status & 0xFF) | ((data1 & 0xFF) << 8) | ((data2 & 0xFF) << 16)
        rc = _winmm.midiOutShortMsg(self._handle, msg)
        _check(rc, "midiOutShortMsg")

    def send_sysex(self, data: bytes) -> None:
        """Send a SysEx message. ``data`` MUST start with 0xF0 and end with 0xF7."""
        if not self._handle:
            raise MidiError("port is closed")
        if not data or data[0] != 0xF0 or data[-1] != 0xF7:
            raise ValueError("SysEx data must start with 0xF0 and end with 0xF7")

        # Reap any prior headers winmm has finished with so the list doesn't grow.
        self._reap_finished()

        buf = ctypes.create_string_buffer(data, len(data))
        hdr = MIDIHDR()
        hdr.lpData = ctypes.cast(buf, ctypes.c_char_p)
        hdr.dwBufferLength = len(data)
        hdr.dwBytesRecorded = len(data)
        hdr.dwFlags = 0
        # Pin the buffer for the lifetime of the header.
        hdr._buffer = buf  # type: ignore[attr-defined]

        rc = _winmm.midiOutPrepareHeader(
            self._handle, ctypes.byref(hdr), ctypes.sizeof(hdr),
        )
        _check(rc, "midiOutPrepareHeader")
        rc = _winmm.midiOutLongMsg(
            self._handle, ctypes.byref(hdr), ctypes.sizeof(hdr),
        )
        if rc != MMSYSERR_NOERROR:
            _winmm.midiOutUnprepareHeader(
                self._handle, ctypes.byref(hdr), ctypes.sizeof(hdr),
            )
            _check(rc, "midiOutLongMsg")
        self._pending.append(hdr)

    # ------------------------------------------------------------------

    def _reap_finished(self) -> None:
        still_pending: list[MIDIHDR] = []
        for hdr in self._pending:
            if hdr.dwFlags & MHDR_DONE:
                _winmm.midiOutUnprepareHeader(
                    self._handle, ctypes.byref(hdr), ctypes.sizeof(hdr),
                )
            else:
                still_pending.append(hdr)
        self._pending = still_pending

    def __enter__(self) -> "MidiOut":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
