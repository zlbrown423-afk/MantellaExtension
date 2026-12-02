"""Keep ``places_installed.json`` in step with the load order, without the player doing anything.

At server start: when ``plugins.txt`` (or the game's Data folder listing) is newer than the last scan, the plugins
are scanned again on a background thread (``extract_places.py``; read-only, about half a minute for the whole game
in Python, so never on a request path), then the gazetteer is rebuilt. Until it finishes, the previous scan (or the
vanilla list) is used. Off with ``MANTELLA_LW_PLACES_SCAN=0`` (the file is then only made by hand).
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from livingworld.grounding import extract_places, gazetteer
from src import utils

logger = utils.get_logger()
ENV = "MANTELLA_LW_PLACES_SCAN"
DATA_ENV = "MANTELLA_LW_GAME_DATA"    # the game's Data folder, when Mantella's own config does not lead to it


def enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() not in {"0", "false", "no", "off"}


def plugins_txt(game_folder_name: str = "Skyrim VR") -> Path | None:
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return None
    path = Path(local) / game_folder_name / "plugins.txt"
    return path if path.exists() else None


def data_folder(mod_path: str | None) -> Path | None:
    """The game's Data folder (the one holding Skyrim.esm): MANTELLA_LW_GAME_DATA, else Mantella's mod folder or a
    folder above it (run from source, the mod folder is often Vortex staging, which has no Skyrim.esm)."""
    candidates = []
    explicit = os.environ.get(DATA_ENV, "").strip()
    if explicit:
        candidates.append(Path(explicit))
    if mod_path:
        base = Path(mod_path)
        if base.name.lower().endswith(".esp"):          # Mantella's mod_path ends in Sound/Voice/Mantella.esp
            base = base.parent.parent.parent
        candidates += [base, *[p / "Data" for p in base.parents][:4], *list(base.parents)[:4]]
    for c in candidates:
        if (c / "Skyrim.esm").exists():
            return c
    return None


def stale(out: Path, plugins: Path | None, data: Path) -> bool:
    if not out.exists():
        return True
    made = out.stat().st_mtime
    if plugins is not None and plugins.stat().st_mtime > made:
        return True
    try:
        return data.stat().st_mtime > made     # a plugin file added or removed changes the folder's time
    except OSError:
        return False


def start(save_folder: str, mod_path: str | None, game_folder_name: str = "Skyrim VR") -> Path | None:
    """Point the gazetteer at this install's scan, and refresh it in the background if it is out of date."""
    out = Path(save_folder) / "data" / "livingworld" / gazetteer.INSTALLED_FILE
    gazetteer.set_installed_path(out)
    data = data_folder(mod_path) if enabled() else None
    if data is None:
        if enabled():
            logger.log(23, f"Living World grounding: game Data folder not found; set {DATA_ENV} to scan mod places")
        return out
    plugins = plugins_txt(game_folder_name)
    if not stale(out, plugins, data):
        return out

    def run() -> None:
        started = time.perf_counter()
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_suffix(".tmp")
            extract_places.main(str(data), str(plugins) if plugins else None, str(tmp))
            os.replace(tmp, out)
            gazetteer.reset()
            logger.log(23, f"Living World grounding: scanned the installed plugins for places in "
                           f"{time.perf_counter() - started:.1f} s ({out})")
        except Exception:
            logger.exception("Living World grounding: could not scan the installed plugins; using the last list")

    threading.Thread(target=run, name="lw-places-scan", daemon=True).start()
    return out
