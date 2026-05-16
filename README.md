# LTC -> MTC Bridge

A small Windows desktop app that listens to SMPTE LTC (Linear Timecode) on an
audio input and re-broadcasts it as MIDI Timecode (MTC) on a chosen MIDI
output, in real time.

## Features

- Pick the audio host API (MME / DirectSound / WASAPI / ASIO), input device,
  sample rate and channel.
- Pick the MIDI output port.
- Live timecode display with detected frame rate (24 / 25 / 29.97 DF / 30) and
  playback direction.
- Emits MTC quarter-frame messages during steady playback and a Full-Frame
  SysEx whenever the source jumps (cue / locate / drop-out).

## Requirements

- Windows 10 / 11
- Python 3.10 or newer (3.13 works — MIDI uses Windows `winmm.dll` via ctypes,
  no compiler or python-rtmidi build needed).
- A MIDI output port. If you only have hardware MIDI in/out via audio
  interface drivers, those will appear in the dropdown. For routing to other
  software on the same machine install
  [loopMIDI](https://www.tobias-erichsen.de/software/loopmidi.html).

## Install (run from source)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Run

```powershell
.\.venv\Scripts\python.exe app.py
```

1. Choose your audio driver, then the input device that's receiving LTC.
2. Pick the sample rate and the input channel that carries LTC.
3. Pick the MIDI output port that should receive MTC.
4. Click Start.

The big timecode readout updates once per LTC frame. The status bar at the
bottom shows the running configuration and any errors (xruns, MIDI send
failures, etc.).

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

`test_ltc_pipeline.py` synthesises LTC waveforms at 24/25/30 fps, feeds them
through the decoder in 256-sample blocks, and checks that the decoded frames
match the input.

## Build a standalone .exe

```powershell
.\.venv\Scripts\Activate.ps1
pip install pyinstaller
.\build_exe.ps1
```

That drops `dist\LtcMtcBridge.exe` (single file, around 23 MB). No Python
runtime needed on the target machine — just copy the exe and run it.

PyInstaller flags used (see `build_exe.ps1`):

- `--onefile` — one self-extracting executable.
- `--windowed` — no console window behind the GUI.
- `--collect-binaries sounddevice` / `--collect-data sounddevice` — bundles
  the PortAudio DLL that sounddevice depends on.

First launch of a `--onefile` build takes a couple of seconds while
PyInstaller extracts to a temp folder; use `--onedir` if you'd rather trade
that for instant start at the cost of a folder of files.

## Files

- `ltc_decoder.py` - streaming biphase-mark decoder, sync-word detection,
  frame-rate snap.
- `mtc_encoder.py` - quarter-frame and full-frame SysEx generator.
- `winmidi.py` - tiny ctypes wrapper around `winmm.dll` for MIDI output.
- `ltc_generator.py` - LTC waveform synthesiser used by the tests.
- `app.py` - Tkinter GUI and PortAudio / winmidi glue.
- `test_ltc_pipeline.py` - decoder roundtrip tests.
- `build_exe.ps1` - PyInstaller build script.

## Notes

- The decoder auto-calibrates the bit-cell width per stream, so it copes with
  off-spec source levels and small sample-rate drift.
- Frame-rate snapping uses the inter-frame interval against the standard set
  (23.976, 24, 25, 29.97, 30); other rates will round to the nearest.
- MTC latency is bounded by the audio block size (default 256 samples ~=
  5 ms at 48 kHz) plus one LTC frame.
