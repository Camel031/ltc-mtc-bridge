# LTC -> MTC Bridge

A Windows desktop app that listens to SMPTE LTC (Linear Timecode) on an audio
input and re-broadcasts it as MIDI Timecode (MTC) on a chosen MIDI output, in
real time. Designed for driving lighting consoles (grandMA, etc.) and DAWs
from any LTC source: generators, video playback software, or another machine
on the SDI/audio bus.

![LTC -> MTC Bridge main window: audio and MIDI pickers, timecode readout and live stats](docs/images/main-window.png)

The main window before Start: pick the audio input carrying LTC and the MIDI
port to send MTC on, then press Start. The readout and stats fill in once
LTC arrives.

## Features

- Pick the audio host API (MME / DirectSound / WASAPI / ASIO), input device,
  sample rate and channel.
- Pick the MIDI output port (any Windows MIDI device, including loopMIDI
  virtual ports).
- Manual MTC frame-rate lock (Auto / 24 / 25 / 29.97 NDF / 29.97 DF / 30) so
  the receiver gets a stable rate code even when the source clock drifts.
- Live timecode display with detected fps and playback direction.
- Continuous MTC Quarter-Frame stream at standard cadence (4 QF per LTC
  frame, evenly spaced). Never mixes in Full-Frame SysEx mid-stream, because that
  pattern triggers re-locate pauses on grandMA and most lighting consoles.
- Settings persistence: every dropdown selection is remembered across runs
  (stored in `%APPDATA%\LtcMtcBridge\settings.json`). Delete that file to
  reset to defaults.
- Live stats: LTC frames decoded, MIDI messages sent, MIDI dispatch rate
  (msg/s) and audio xrun count, refreshed twice a second under the
  timecode display.

## Download

[Latest release](https://github.com/Camel031/ltc-mtc-bridge/releases): grab
`LtcMtcBridge.exe`, no install needed.

## Requirements

- Windows 10 / 11
- The exe is fully self-contained; no Python install required on the target
  machine.
- A MIDI output port. If you only have hardware MIDI via audio interface
  drivers, those will appear in the dropdown. For routing MTC to software on
  the same machine, install
  [loopMIDI](https://www.tobias-erichsen.de/software/loopmidi.html).

## First-run notes

### "Windows protected your PC" (SmartScreen)

The exe is not code-signed, so Microsoft Defender SmartScreen will warn the
first time you run it. To proceed:

1. Click **More info**
2. Click **Run anyway**

You only need to do this once per downloaded file. If the warning keeps
re-appearing every time you launch, the file has the
"Mark-of-the-Web" tag from your browser. Right-click the exe →
**Properties** → tick **Unblock** at the bottom → OK. Subsequent runs
will skip the warning.

A real bypass requires an EV code-signing certificate (around USD 200-500
per year from Sectigo / DigiCert / etc.). That's the only way Microsoft
considers a binary trusted out of the gate. Standard OV certificates also
work eventually but need download volume to build reputation.

### Sign the exe with a Camel0311 self-signed certificate

The release artifacts on GitHub are signed with a self-signed
code-signing certificate so the publisher shows as `Camel0311` instead
of `Unknown publisher`. Two PowerShell helpers ship with the repo:

```powershell
# After running build_exe.ps1: creates a cert in CurrentUser\My if
# none exists, then signs dist\LtcMtcBridge.exe with a DigiCert
# timestamp. Subsequent runs reuse the same cert.
.\sign_exe.ps1
```

```powershell
# One-time per machine: copy the public cert into CurrentUser's
# Trusted Root + Trusted Publisher stores so Authenticode reports
# Status = Valid and SmartScreen / UAC stop warning locally.
.\install_cert.ps1
```

The self-signed root is **not** trusted on other people's machines by
default. They will still see SmartScreen ("Run anyway") and right-click
Properties will say "Verified publisher: Camel0311 (Untrusted)". To get
SmartScreen out of the way globally you would need an EV code-signing
certificate (~USD 200-500/year). The self-signed workflow is meant for
clear publisher identification, not warning-free distribution.

### Icon doesn't update after replacing the exe

Windows aggressively caches exe icons. After overwriting the exe with a
new build, Explorer / taskbar may still show the old icon. Fixes:

- Rename the file once (e.g. `LtcMtcBridge_v04.exe`); a new filename
  forces Windows to re-extract.
- Or run `ie4uinit.exe -show` from PowerShell to flush the shell icon
  cache, then refresh the folder.

The window's title-bar icon (set inside the app) and the icon embedded
in the exe itself are always correct in the build; this caching only
affects what Explorer chooses to draw.

## Quick start

1. Run `LtcMtcBridge.exe`.
2. Audio Driver: pick **Windows WASAPI** (see notes below).
3. Audio Input: pick the device receiving LTC.
4. Sample Rate: match what your source is producing (48000 is the common
   one; 44100 also works).
5. Input Channel: the channel carrying LTC (usually 1).
6. MIDI Device: pick the port your receiver listens on.
7. MTC Frame Rate: lock to the rate your LTC source is generating (24 / 25 /
   29.97 NDF / 29.97 DF / 30). Auto-detect is fine but locking is more
   reliable.
8. Click Start. Big timecode readout should advance; the status bar shows
   the live config.

## Practical setup notes

### Pick WASAPI, not MME

The audio host API matters more than people expect for real-time MTC:

| API | Typical buffer | Real-time suitability |
| --- | --- | --- |
| MME | 50 - 200 ms | Poor. A single callback can deliver several LTC frames at once. |
| DirectSound | 30 - 100 ms | Marginal. |
| WASAPI | 10 - 20 ms | Good. Standard modern Windows audio path. |
| ASIO | 2 - 10 ms | Best. Use if your interface ships an ASIO driver. |

The app defaults to WASAPI when available, and shows a status-bar note if
you pick MME or DirectSound. MME can technically work (the encoder
compensates for bursty audio delivery), but WASAPI / ASIO are noticeably
more stable, especially over long runs.

### Routing LTC from another app on the same machine

If your LTC is being generated by software on the same PC (a video player,
DAW, etc.), you need a virtual audio cable to route its output into this
app's input:

- [VB-Audio Voicemeeter](https://vb-audio.com/Voicemeeter/): flexible
  mixer, multi-channel virtual buses.
- [VB-Audio Virtual Cable](https://vb-audio.com/Cable/): simpler one-cable
  install.

With Voicemeeter:

1. Route the source app's output to Voicemeeter Input or Voicemeeter Aux
   Input (B1 or B2).
2. In the bridge app, pick the corresponding `Voicemeeter Out B1` /
   `Voicemeeter Out B2` device.
3. Set Voicemeeter's Engine Settings buffer to 256 or 512 samples. Bigger
   buffers let MME work but add latency.

### Routing MTC to another app on the same machine

Windows has no built-in virtual MIDI loopback. Install
[loopMIDI](https://www.tobias-erichsen.de/software/loopmidi.html), create a
port, and pick that port in the bridge. The receiver app on the same machine
listens to the same port name.

For grandMA3 onPC, MA's installer creates an `MA Timecode` MIDI device
automatically; pick that.

### grandMA / grandMA3 receiver settings

In MA's Timecode menu:

- Source: set the timecode slot's source to **MIDI**.
- Frame Rate: match the rate locked in this bridge. If you locked 30, MA
  must also be 30. Mismatches will play but TC values drift.
- The timecode slot needs to be assigned to a sequence before it runs.

If MA shows TC advancing but no cues fire, the issue is the show file, not
the MTC link. Confirm the slot is assigned and the sequence is enabled.

## Build from source

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python app.py
```

### Build a standalone .exe

```powershell
pip install pyinstaller
.\build_exe.ps1
```

That drops `dist\LtcMtcBridge.exe` (single file, ~23 MB).

### Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

`test_ltc_pipeline.py` synthesizes LTC waveforms at 24 / 25 / 30 fps, feeds
them through the decoder in 256-sample blocks, and checks roundtrip
correctness plus fps stability, MTC cadence preservation, and the QF-only
output contract.

## Architecture

- `ltc_decoder.py`: streaming biphase-mark decoder. Sample-accurate sync
  detection, frame-rate auto-snap with hysteresis, forward and reverse
  playback.
- `mtc_encoder.py`: Quarter-Frame dispatcher. Sends 4 of the 8 QF pieces
  per LTC frame at standard cadence (`fps * 4` Hz). Snapshots the TC at
  the start of each 8-piece cycle so the receiver always assembles a
  self-consistent value. Background scheduler thread keeps QFs flowing
  continuously even when a large audio buffer delivers multiple LTC
  frames in one go.
- `winmidi.py`: ctypes wrapper around `winmm.dll`; no python-rtmidi build
  step.
- `settings.py`: JSON persistence for UI selections under `%APPDATA%`.
- `ltc_generator.py`: LTC waveform synthesizer used by the tests.
- `app.py`: Tkinter GUI and PortAudio / winmidi glue.
- `build_exe.ps1`: PyInstaller one-file build script.
- `icon.ico` / `make_icon.py`: bundled window-and-exe icon, plus the
  Pillow script that regenerates it (run only when you want to redesign
  the icon).

## Credits

Reference implementation: [x42/ltc-tools/jltc2mtc.c](https://github.com/x42/ltc-tools/blob/master/jltc2mtc.c)
by Robin Gareus (author of [libltc](https://github.com/x42/libltc)). The QF
dispatch and cycle-counter design here mirrors that bridge's behavior.

## Notes / known limits

- MTC latency is bounded by the audio block size plus one LTC frame.
  Practical end-to-end (LTC sample arrival -> MIDI byte on wire) is
  typically 15-40 ms with WASAPI, 80-200+ ms with MME.
- The fps snap table is (23.976, 24, 25, 29.97, 30). Non-standard rates
  round to the nearest.
- Drop-frame is honored when locked manually (`29.97 DF`). Auto-detect
  reads the drop-frame flag from the LTC frame itself.

## License

MIT. See [LICENSE](LICENSE).
