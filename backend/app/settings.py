"""User settings persisted beside the DB (survive in-place app updates).

Only settings the API process needs belong here; purely visual preferences
stay in the dashboard's localStorage. The file is intentionally small and
fail-soft: a missing or corrupt config must never block ingestion.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from .paths import user_data_dir

log = logging.getLogger(__name__)

SETTINGS_FILE = "config.json"
MAX_EXPORT_DIRS = 20

#: DPS divisor window. ``quest`` (default) ends every window at the
#: party's last hit (quest end), from each hunter's own first hit —
#: matching the in-game HunterPie meter. ``engagement`` divides by active
#: fighting time instead (own first hit -> own last hit).
DPS_WINDOW_ENGAGEMENT = "engagement"
DPS_WINDOW_QUEST = "quest"
DPS_WINDOWS = frozenset({DPS_WINDOW_ENGAGEMENT, DPS_WINDOW_QUEST})
#: Fresh installs (and hand-edited configs with unknown values) get this.
DEFAULT_DPS_WINDOW = DPS_WINDOW_QUEST
#: Quest-objective filter. When on, a hunt whose monster was not the quest
#: objective is still imported but auto-hidden (``ignored``), exactly like
#: pressing Ignore — and switching the option off restores those hunts.
DEFAULT_QUEST_TARGETS_ONLY = False
#: Hunt data source filter. When on, only hunts captured by the HunterPie
#: companion (with granular DPS snapshots/curves) are included in the
#: dashboard; REFramework-only hunts stay in the DB and the hunt manager.
DEFAULT_HUNTERPIE_ONLY = False


def settings_path() -> Path:
    """Writable config path, beside ``$HUNTS_DB`` when that is set.

    The packaged app already points ``HUNTS_DB`` at the per-user data dir, so
    this keeps desktop behavior and also persists settings in Docker, where
    only the database directory is mounted.
    """
    db = os.environ.get("HUNTS_DB")
    if db:
        return Path(db).expanduser().resolve().parent / SETTINGS_FILE
    return user_data_dir() / SETTINGS_FILE


def _defaults() -> dict:
    return {"export_dirs": [], "dps_window": DEFAULT_DPS_WINDOW,
            "quest_targets_only": DEFAULT_QUEST_TARGETS_ONLY,
            "hunterpie_only": DEFAULT_HUNTERPIE_ONLY,
            "quest_targets_backfilled": False,
            # UI bookkeeping: the last app version whose release note was
            # acknowledged. Kept server-side because the desktop app's origin
            # (and therefore localStorage) can change between launches.
            "whats_new_seen": ""}


def load_settings(path: Path | None = None) -> dict:
    """Read the settings dict, returning defaults when unavailable.

    Unknown ``dps_window`` values fall back to the default (never crash
    on a hand-edited config)."""
    path = path or settings_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _defaults()
    except (OSError, ValueError) as e:
        log.warning("could not read settings %s: %s", path, e)
        return _defaults()
    if not isinstance(raw, dict):
        return _defaults()
    dirs = raw.get("export_dirs")
    window = raw.get("dps_window", DEFAULT_DPS_WINDOW)
    return {
        "export_dirs": [d for d in dirs if isinstance(d, str)]
        if isinstance(dirs, list) else [],
        "dps_window": window if window in DPS_WINDOWS else DEFAULT_DPS_WINDOW,
        "quest_targets_only": raw.get("quest_targets_only") is True,
        "hunterpie_only": raw.get("hunterpie_only") is True,
        # Bookkeeping (not a user preference): survives load/save so every
        # settings PUT doesn't re-arm the one-time target backfill.
        "quest_targets_backfilled": raw.get("quest_targets_backfilled") is True,
        # Likewise: the acknowledged release note must survive settings PUTs.
        "whats_new_seen": (raw.get("whats_new_seen")
                           if isinstance(raw.get("whats_new_seen"), str) else ""),
    }


def save_settings(data: dict, path: Path | None = None) -> None:
    """Atomically write the settings dict (temp file + replace)."""
    path = path or settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def configured_export_dirs(path: Path | None = None) -> list[Path]:
    """Extra HuntExports folders added by the user (may not exist)."""
    return [Path(d) for d in load_settings(path)["export_dirs"]]


def dps_window(path: Path | None = None) -> str:
    """Active DPS divisor window (``engagement`` or ``quest``)."""
    return load_settings(path)["dps_window"]


def quest_targets_only(path: Path | None = None) -> bool:
    """True when non-objective monsters should be imported hidden."""
    return load_settings(path)["quest_targets_only"]


def hunterpie_only(path: Path | None = None) -> bool:
    """True when stats/listings should exclude REFramework-only hunts."""
    return load_settings(path)["hunterpie_only"]


def quest_targets_backfilled(path: Path | None = None) -> bool:
    """True once a forced re-import has tried to recover old target identity."""
    return load_settings(path)["quest_targets_backfilled"]


def mark_quest_targets_backfilled(path: Path | None = None) -> None:
    """Record that the exports were rechecked for target identity."""
    path = path or settings_path()
    data = load_settings(path)
    data["quest_targets_backfilled"] = True
    save_settings(data, path)


def whats_new_seen(path: Path | None = None) -> str:
    """Last app version whose "what's new" note was acknowledged ('' = never)."""
    return load_settings(path)["whats_new_seen"]


def mark_whats_new_seen(version: str, path: Path | None = None) -> None:
    """Remember that the release note for ``version`` was closed.

    Stored beside the DB rather than in the dashboard's localStorage: the
    packaged app used to pick a random loopback port, so each launch was a
    different origin and the note reappeared every time.
    """
    path = path or settings_path()
    data = load_settings(path)
    data["whats_new_seen"] = version
    save_settings(data, path)
