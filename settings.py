"""User-settings persistence for the LTC -> MTC Bridge app.

Stored as JSON in ``%APPDATA%\\LtcMtcBridge\\settings.json`` on Windows and
in ``~/.config/LtcMtcBridge/settings.json`` elsewhere. The schema is a flat
dict of UI field values (host API name, device label, sample rate, channel,
MIDI port name, fps selection). All failures (missing dir, permission
errors, corrupt JSON) are silently ignored — the app stays fully usable
without a settings file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict


APP_DIR_NAME = "LtcMtcBridge"
FILENAME = "settings.json"


def _settings_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home())
        return Path(base) / APP_DIR_NAME
    return Path.home() / ".config" / APP_DIR_NAME


def settings_path() -> Path:
    return _settings_dir() / FILENAME


def load() -> Dict[str, Any]:
    p = settings_path()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save(data: Dict[str, Any]) -> None:
    p = settings_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps(data, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        pass
