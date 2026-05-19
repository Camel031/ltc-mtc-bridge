"""LTC -> MTC bridge with a Tkinter GUI.

Pick a Windows audio driver / input device and a MIDI output port, hit Start,
and the app will decode LTC arriving on the selected audio channel and emit
MIDI Timecode (quarter-frame messages at standard cadence). UI selections
are persisted to %APPDATA%/LtcMtcBridge/settings.json so the dropdowns come
back the way you left them.
"""

from __future__ import annotations

import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox
from typing import Optional

import numpy as np
import sounddevice as sd

import settings
import winmidi
from ltc_decoder import LtcDecoder, LtcFrame
from mtc_encoder import MtcEncoder, Message, ShortMessage, SysExMessage


APP_TITLE = "LTC -> MTC Bridge"
DEFAULT_SAMPLE_RATE = 48000
DEFAULT_BLOCK_SIZE = 256  # ~5 ms at 48 kHz keeps quarter-frame latency low


def _resource_path(name: str) -> str:
    """Locate a bundled asset both in dev mode and in a PyInstaller onefile."""
    if hasattr(sys, "_MEIPASS"):
        return os.path.join(sys._MEIPASS, name)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), name)


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("560x460")
        self.minsize(520, 400)

        # Set the window icon if one is bundled. Failure is non-fatal —
        # the default Tk feather just keeps showing up.
        try:
            self.iconbitmap(_resource_path("icon.ico"))
        except tk.TclError:
            pass

        # --- audio / midi state ---------------------------------------
        self._stream: Optional[sd.InputStream] = None
        self._midi_out: Optional[winmidi.MidiOut] = None
        self._decoder: Optional[LtcDecoder] = None
        self._encoder: Optional[MtcEncoder] = None
        self._selected_channel_idx = 0

        # --- stats counters ------------------------------------------
        self._xrun_count = 0
        self._block_count = 0
        self._stats_last_time: Optional[float] = None
        self._stats_last_msg_count = 0

        # Cross-thread message queue: audio callback -> Tk main loop.
        self._events: "queue.Queue[tuple]" = queue.Queue()
        self._lock = threading.Lock()

        # --- enumerate devices ----------------------------------------
        self._host_apis = list(sd.query_hostapis())
        self._all_devices = list(sd.query_devices())
        self._midi_ports = winmidi.get_output_names()
        self._device_index_map: list[int] = []

        self._build_ui()
        self._refresh_devices_for_host()
        # Apply persisted UI selections, if any, on top of the defaults.
        self._apply_saved_settings(settings.load())

        self.after(50, self._drain_events)
        self.after(500, self._update_stats)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        pad = {"padx": 8, "pady": 4}

        frame = ttk.Frame(self)
        frame.pack(fill="both", expand=True, padx=12, pady=12)
        frame.columnconfigure(1, weight=1)

        ttk.Label(frame, text="Audio Driver:").grid(row=0, column=0, sticky="w", **pad)
        self._host_var = tk.StringVar()
        self._host_combo = ttk.Combobox(
            frame, textvariable=self._host_var, state="readonly",
            values=[h["name"] for h in self._host_apis],
        )
        self._host_combo.grid(row=0, column=1, sticky="ew", **pad)
        if self._host_apis:
            # Prefer WASAPI when available — MME's large host buffers tend
            # to deliver many LTC frames per audio callback, which strains
            # MTC cadence on the output side.
            preferred = next(
                (i for i, h in enumerate(self._host_apis)
                 if "wasapi" in h["name"].lower()),
                sd.default.hostapi if 0 <= sd.default.hostapi < len(self._host_apis) else 0,
            )
            self._host_combo.current(preferred)
        self._host_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_host_changed())

        ttk.Label(frame, text="Audio Input:").grid(row=1, column=0, sticky="w", **pad)
        self._device_var = tk.StringVar()
        self._device_combo = ttk.Combobox(
            frame, textvariable=self._device_var, state="readonly", values=[],
        )
        self._device_combo.grid(row=1, column=1, sticky="ew", **pad)

        ttk.Label(frame, text="Sample Rate:").grid(row=2, column=0, sticky="w", **pad)
        self._rate_var = tk.StringVar(value=str(DEFAULT_SAMPLE_RATE))
        self._rate_combo = ttk.Combobox(
            frame, textvariable=self._rate_var, state="readonly",
            values=["44100", "48000", "88200", "96000"],
        )
        self._rate_combo.grid(row=2, column=1, sticky="ew", **pad)

        ttk.Label(frame, text="Input Channel:").grid(row=3, column=0, sticky="w", **pad)
        self._channel_var = tk.StringVar(value="1")
        self._channel_combo = ttk.Combobox(
            frame, textvariable=self._channel_var, state="readonly", values=["1"],
        )
        self._channel_combo.grid(row=3, column=1, sticky="ew", **pad)

        ttk.Label(frame, text="MIDI Device:").grid(row=4, column=0, sticky="w", **pad)
        self._midi_var = tk.StringVar()
        midi_values = self._midi_ports if self._midi_ports else ["(no MIDI outputs available)"]
        self._midi_combo = ttk.Combobox(
            frame, textvariable=self._midi_var, state="readonly", values=midi_values,
        )
        self._midi_combo.current(0)
        self._midi_combo.grid(row=4, column=1, sticky="ew", **pad)

        ttk.Label(frame, text="MTC Frame Rate:").grid(row=5, column=0, sticky="w", **pad)
        self._fps_var = tk.StringVar(value="Auto (detect from LTC)")
        self._fps_combo = ttk.Combobox(
            frame, textvariable=self._fps_var, state="readonly",
            values=[
                "Auto (detect from LTC)",
                "24",
                "25",
                "29.97 NDF",
                "29.97 DF",
                "30",
            ],
        )
        self._fps_combo.current(0)
        self._fps_combo.grid(row=5, column=1, sticky="ew", **pad)
        self._fps_combo.bind("<<ComboboxSelected>>", lambda _e: self._apply_fps_override())

        ttk.Button(frame, text="Refresh", command=self._refresh_all).grid(
            row=6, column=1, sticky="e", **pad,
        )

        display_frame = ttk.LabelFrame(frame, text="Timecode")
        display_frame.grid(row=7, column=0, columnspan=2, sticky="nsew", **pad)
        display_frame.columnconfigure(0, weight=1)
        self._tc_var = tk.StringVar(value="--:--:--:--")
        ttk.Label(
            display_frame, textvariable=self._tc_var,
            font=("Consolas", 32, "bold"), anchor="center",
        ).grid(row=0, column=0, sticky="nsew", pady=12)

        info_row = ttk.Frame(display_frame)
        info_row.grid(row=1, column=0, sticky="ew", padx=8, pady=(0, 4))
        info_row.columnconfigure(1, weight=1)
        info_row.columnconfigure(3, weight=1)
        ttk.Label(info_row, text="Rate:").grid(row=0, column=0, sticky="w")
        self._rate_disp = tk.StringVar(value="--")
        ttk.Label(info_row, textvariable=self._rate_disp).grid(row=0, column=1, sticky="w", padx=(4, 16))
        ttk.Label(info_row, text="Direction:").grid(row=0, column=2, sticky="w")
        self._dir_disp = tk.StringVar(value="--")
        ttk.Label(info_row, textvariable=self._dir_disp).grid(row=0, column=3, sticky="w", padx=4)

        stats_row = ttk.Frame(display_frame)
        stats_row.grid(row=2, column=0, sticky="ew", padx=8, pady=(0, 4))
        stats_row.columnconfigure(1, weight=1)
        stats_row.columnconfigure(3, weight=1)
        ttk.Label(stats_row, text="LTC frames:").grid(row=0, column=0, sticky="w")
        self._ltc_count_var = tk.StringVar(value="0")
        ttk.Label(stats_row, textvariable=self._ltc_count_var).grid(row=0, column=1, sticky="w", padx=(4, 16))
        ttk.Label(stats_row, text="MIDI sent:").grid(row=0, column=2, sticky="w")
        self._midi_count_var = tk.StringVar(value="0")
        ttk.Label(stats_row, textvariable=self._midi_count_var).grid(row=0, column=3, sticky="w", padx=4)

        stats_row2 = ttk.Frame(display_frame)
        stats_row2.grid(row=3, column=0, sticky="ew", padx=8, pady=(0, 8))
        stats_row2.columnconfigure(1, weight=1)
        stats_row2.columnconfigure(3, weight=1)
        ttk.Label(stats_row2, text="MIDI rate:").grid(row=0, column=0, sticky="w")
        self._midi_rate_var = tk.StringVar(value="-- msg/s")
        ttk.Label(stats_row2, textvariable=self._midi_rate_var).grid(row=0, column=1, sticky="w", padx=(4, 16))
        ttk.Label(stats_row2, text="Audio xruns:").grid(row=0, column=2, sticky="w")
        self._xrun_var = tk.StringVar(value="0")
        ttk.Label(stats_row2, textvariable=self._xrun_var).grid(row=0, column=3, sticky="w", padx=4)

        frame.rowconfigure(7, weight=1)

        btn_row = ttk.Frame(frame)
        btn_row.grid(row=8, column=0, columnspan=2, sticky="ew", **pad)
        btn_row.columnconfigure(1, weight=1)
        self._start_btn = ttk.Button(btn_row, text="Start", command=self._start)
        self._start_btn.grid(row=0, column=0, padx=4)
        self._stop_btn = ttk.Button(btn_row, text="Stop", command=self._stop, state="disabled")
        self._stop_btn.grid(row=0, column=1, sticky="w", padx=4)

        self._status_var = tk.StringVar(value="Idle.")
        ttk.Label(self, textvariable=self._status_var, relief="sunken", anchor="w").pack(
            side="bottom", fill="x",
        )

    # ------------------------------------------------------------------
    # Device enumeration
    # ------------------------------------------------------------------

    def _refresh_all(self) -> None:
        if self._stream is not None:
            messagebox.showinfo(APP_TITLE, "Stop the bridge before refreshing devices.")
            return
        self._host_apis = list(sd.query_hostapis())
        self._all_devices = list(sd.query_devices())
        self._midi_ports = winmidi.get_output_names()

        self._host_combo["values"] = [h["name"] for h in self._host_apis]
        if self._host_apis and not self._host_var.get():
            self._host_combo.current(0)

        midi_values = self._midi_ports if self._midi_ports else ["(no MIDI outputs available)"]
        self._midi_combo["values"] = midi_values
        self._midi_combo.current(0)

        self._refresh_devices_for_host()

    def _on_host_changed(self) -> None:
        self._refresh_devices_for_host()
        host = self._host_var.get().lower()
        if "mme" in host or "directsound" in host:
            self._status_var.set(
                f"Note: {self._host_var.get()} uses large host buffers and"
                " may cause MTC stutter on the receiver. Prefer WASAPI if"
                " your interface supports it."
            )
        elif self._stream is None:
            self._status_var.set("Idle.")

    def _refresh_devices_for_host(self) -> None:
        host_name = self._host_var.get()
        host_idx = next((i for i, h in enumerate(self._host_apis) if h["name"] == host_name), None)
        if host_idx is None:
            self._device_combo["values"] = []
            return

        labels: list[str] = []
        self._device_index_map = []
        for i, dev in enumerate(self._all_devices):
            if dev["hostapi"] != host_idx:
                continue
            if dev["max_input_channels"] <= 0:
                continue
            labels.append(f"{dev['name']}  ({dev['max_input_channels']}ch)")
            self._device_index_map.append(i)

        self._device_combo["values"] = labels
        if labels:
            self._device_combo.current(0)
            self._update_channels_for_device()
        else:
            self._device_var.set("")
            self._channel_combo["values"] = []
            self._channel_var.set("")
        self._device_combo.bind("<<ComboboxSelected>>", lambda _e: self._update_channels_for_device())

    # ------------------------------------------------------------------
    # Settings persistence
    # ------------------------------------------------------------------

    def _gather_settings(self) -> dict:
        return {
            "host_api": self._host_var.get(),
            "device_label": self._device_var.get(),
            "sample_rate": self._rate_var.get(),
            "channel": self._channel_var.get(),
            "midi_port": self._midi_var.get(),
            "fps_selection": self._fps_var.get(),
        }

    def _save_settings(self) -> None:
        try:
            settings.save(self._gather_settings())
        except Exception:
            # Persistence is best-effort; never let a settings problem
            # break the running bridge.
            pass

    def _apply_saved_settings(self, saved: dict) -> None:
        if not saved:
            return

        # Host API — if a saved one matches, re-select it and refresh the
        # device list before applying the device selection.
        host = saved.get("host_api")
        host_values = list(self._host_combo["values"])
        if host and host in host_values:
            self._host_combo.current(host_values.index(host))
            self._refresh_devices_for_host()

        device = saved.get("device_label")
        device_values = list(self._device_combo["values"])
        if device and device in device_values:
            self._device_combo.current(device_values.index(device))
            self._update_channels_for_device()

        rate = saved.get("sample_rate")
        rate_values = list(self._rate_combo["values"]) if hasattr(self, "_rate_combo") else []
        if rate and rate in rate_values:
            self._rate_combo.current(rate_values.index(rate))
        elif rate:
            # Allow custom rates not in the preset list.
            self._rate_var.set(str(rate))

        channel = saved.get("channel")
        channel_values = list(self._channel_combo["values"])
        if channel and channel in channel_values:
            self._channel_combo.current(channel_values.index(channel))

        midi = saved.get("midi_port")
        midi_values = list(self._midi_combo["values"])
        if midi and midi in midi_values:
            self._midi_combo.current(midi_values.index(midi))

        fps = saved.get("fps_selection")
        fps_values = list(self._fps_combo["values"])
        if fps and fps in fps_values:
            self._fps_combo.current(fps_values.index(fps))

    # ------------------------------------------------------------------
    # FPS override handling
    # ------------------------------------------------------------------

    def _parse_fps_selection(self) -> tuple[Optional[float], bool]:
        """Return (fps, drop_frame). fps=None means auto-detect."""
        sel = self._fps_var.get()
        if sel.startswith("Auto"):
            return None, False
        if sel == "24":
            return 24.0, False
        if sel == "25":
            return 25.0, False
        if sel == "29.97 NDF":
            return 29.97, False
        if sel == "29.97 DF":
            return 29.97, True
        if sel == "30":
            return 30.0, False
        return None, False

    def _apply_fps_override(self) -> None:
        if self._encoder is None:
            return
        fps, drop = self._parse_fps_selection()
        self._encoder.set_fps_override(fps, drop)

    def _update_channels_for_device(self) -> None:
        idx = self._device_combo.current()
        if idx < 0 or idx >= len(self._device_index_map):
            return
        dev = self._all_devices[self._device_index_map[idx]]
        ch_count = int(dev["max_input_channels"])
        values = [str(i + 1) for i in range(ch_count)]
        self._channel_combo["values"] = values
        if values:
            self._channel_combo.current(0)

    # ------------------------------------------------------------------
    # Start / Stop
    # ------------------------------------------------------------------

    def _start(self) -> None:
        if self._stream is not None:
            return

        if not self._midi_ports:
            messagebox.showerror(APP_TITLE, "No MIDI output ports available.")
            return

        dev_idx_in_list = self._device_combo.current()
        if dev_idx_in_list < 0 or dev_idx_in_list >= len(self._device_index_map):
            messagebox.showerror(APP_TITLE, "Select an audio input device.")
            return
        device_index = self._device_index_map[dev_idx_in_list]

        try:
            sample_rate = int(self._rate_var.get())
        except ValueError:
            messagebox.showerror(APP_TITLE, "Invalid sample rate.")
            return

        try:
            channel = int(self._channel_var.get())
        except ValueError:
            messagebox.showerror(APP_TITLE, "Invalid input channel.")
            return

        midi_index = self._midi_combo.current()
        if midi_index < 0 or midi_index >= len(self._midi_ports):
            messagebox.showerror(APP_TITLE, "Select a MIDI output port.")
            return

        try:
            self._midi_out = winmidi.MidiOut(midi_index)
        except (winmidi.MidiError, OSError) as exc:
            messagebox.showerror(APP_TITLE, f"Could not open MIDI port:\n{exc}")
            self._midi_out = None
            return

        self._reset_stats()
        self._encoder = MtcEncoder(send=self._safe_midi_send)
        self._apply_fps_override()
        self._decoder = LtcDecoder(
            sample_rate=sample_rate,
            on_frame=self._on_ltc_frame,
        )

        device_info = self._all_devices[device_index]
        max_ch = int(device_info["max_input_channels"])
        channels_to_read = min(max(channel, 1), max_ch)
        self._selected_channel_idx = channel - 1

        try:
            self._stream = sd.InputStream(
                samplerate=sample_rate,
                device=device_index,
                channels=channels_to_read,
                dtype="float32",
                blocksize=DEFAULT_BLOCK_SIZE,
                callback=self._audio_callback,
            )
            self._stream.start()
        except (sd.PortAudioError, ValueError) as exc:
            self._midi_out.close()
            self._midi_out = None
            self._stream = None
            messagebox.showerror(APP_TITLE, f"Could not open audio input:\n{exc}")
            return

        self._start_btn.configure(state="disabled")
        self._stop_btn.configure(state="normal")
        self._host_combo.configure(state="disabled")
        self._device_combo.configure(state="disabled")
        self._channel_combo.configure(state="disabled")
        self._midi_combo.configure(state="disabled")
        # fps combo stays editable — user can switch rate live
        self._status_var.set(
            f"Running: {device_info['name']} ch{channel} @ {sample_rate} Hz -> {self._midi_ports[midi_index]}"
        )
        # Persist the configuration that just worked.
        self._save_settings()

    def _stop(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except sd.PortAudioError:
                pass
            self._stream = None
        if self._encoder is not None:
            try:
                self._encoder.close()
            except Exception:
                pass
        if self._midi_out is not None:
            try:
                self._midi_out.close()
            except (winmidi.MidiError, OSError):
                pass
            self._midi_out = None
        self._decoder = None
        self._encoder = None

        self._start_btn.configure(state="normal")
        self._stop_btn.configure(state="disabled")
        self._host_combo.configure(state="readonly")
        self._device_combo.configure(state="readonly")
        self._channel_combo.configure(state="readonly")
        self._midi_combo.configure(state="readonly")
        self._status_var.set("Stopped.")
        self._tc_var.set("--:--:--:--")
        self._rate_disp.set("--")
        self._dir_disp.set("--")

    # ------------------------------------------------------------------
    # Audio callback (PortAudio thread)
    # ------------------------------------------------------------------

    def _audio_callback(self, indata, frames, time_info, status) -> None:
        self._block_count += 1
        if status:
            # CallbackFlags is truthy if any flag is set. For an InputStream
            # the one we care about is input_overflow (we couldn't drain the
            # device fast enough and samples were lost — an LTC frame may
            # have been clipped, the receiver may then see a TC jump).
            try:
                if status.input_overflow:
                    self._xrun_count += 1
            except AttributeError:
                self._xrun_count += 1
            self._events.put(("status", str(status)))
        with self._lock:
            if self._decoder is None:
                return
            ch = self._selected_channel_idx
            if ch >= indata.shape[1]:
                ch = 0
            mono = np.ascontiguousarray(indata[:, ch], dtype=np.float32)
            self._decoder.process(mono)

    def _on_ltc_frame(self, frame: LtcFrame) -> None:
        enc = self._encoder
        if enc is not None:
            try:
                enc.feed(frame.hours, frame.minutes, frame.seconds, frame.frames,
                         frame.fps, frame.drop_frame)
            except (winmidi.MidiError, OSError) as exc:
                self._events.put(("status", f"MIDI send failed: {exc}"))
        self._events.put(("frame", frame))

    def _safe_midi_send(self, message: Message) -> None:
        port = self._midi_out
        if port is None:
            return
        try:
            if isinstance(message, ShortMessage):
                port.send_short(message.status, message.data1, message.data2)
            elif isinstance(message, SysExMessage):
                port.send_sysex(message.data)
        except (winmidi.MidiError, OSError) as exc:
            self._events.put(("status", f"MIDI send failed: {exc}"))

    # ------------------------------------------------------------------

    def _update_stats(self) -> None:
        """Refresh the stats labels every ~500 ms."""
        decoder = self._decoder
        encoder = self._encoder

        if decoder is not None:
            self._ltc_count_var.set(str(decoder.frame_count))
        if encoder is not None:
            sent = encoder.messages_sent
            self._midi_count_var.set(str(sent))
            now = time.perf_counter()
            if self._stats_last_time is not None:
                dt = now - self._stats_last_time
                ds = sent - self._stats_last_msg_count
                if dt > 0.05:
                    self._midi_rate_var.set(f"{ds / dt:.0f} msg/s")
            self._stats_last_time = now
            self._stats_last_msg_count = sent
        self._xrun_var.set(str(self._xrun_count))

        self.after(500, self._update_stats)

    def _reset_stats(self) -> None:
        self._xrun_count = 0
        self._block_count = 0
        self._stats_last_time = None
        self._stats_last_msg_count = 0
        self._ltc_count_var.set("0")
        self._midi_count_var.set("0")
        self._midi_rate_var.set("-- msg/s")
        self._xrun_var.set("0")

    def _drain_events(self) -> None:
        try:
            while True:
                kind, payload = self._events.get_nowait()
                if kind == "frame":
                    f: LtcFrame = payload
                    self._tc_var.set(str(f))
                    override_fps, override_df = self._parse_fps_selection()
                    if override_fps is not None:
                        df = " DF" if override_df else ""
                        self._rate_disp.set(f"{override_fps:g} fps{df} (locked)")
                    else:
                        df = " DF" if f.drop_frame else ""
                        self._rate_disp.set(f"{f.fps:g} fps{df} (auto)")
                    self._dir_disp.set("reverse" if f.reverse else "forward")
                elif kind == "status":
                    self._status_var.set(str(payload))
        except queue.Empty:
            pass
        self.after(50, self._drain_events)

    # ------------------------------------------------------------------

    def _on_close(self) -> None:
        self._save_settings()
        self._stop()
        self.destroy()


def main() -> None:
    App().mainloop()


if __name__ == "__main__":
    main()
