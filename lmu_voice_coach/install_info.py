"""Find a Steam install of Le Mans Ultimate and how its plugins are enabled."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

LMU_FOLDER = "Le Mans Ultimate"
LMU_APP_ID = "2399420"


def steam_library_paths(vdf_text: str) -> list[Path]:
    """Paths from a libraryfolders.vdf. Backslash escapes are unescaped."""
    found: list[Path] = []
    for match in re.finditer(r'"path"\s+"([^"]+)"', vdf_text, flags=re.IGNORECASE):
        raw = match.group(1).replace("\\\\", "\\")
        found.append(Path(raw))
    return found


def candidate_vdf_files() -> list[Path]:
    roots = []
    for key in ("ProgramFiles(x86)", "ProgramFiles"):
        value = os.environ.get(key)
        if value:
            roots.append(Path(value) / "Steam")
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(Path(local) / "Steam")
    return [root / "steamapps" / "libraryfolders.vdf" for root in roots]


def find_lmu_install(extra_vdf: list[Path] | None = None) -> Path | None:
    """Return the Le Mans Ultimate install directory, or None."""
    files = list(extra_vdf or []) + candidate_vdf_files()
    libraries: list[Path] = []
    for vdf in files:
        if not vdf.is_file():
            continue
        try:
            text = vdf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        libraries.extend(steam_library_paths(text))
        if LMU_APP_ID in text:
            # The app id only tells us the library that owns the game.
            # The folder name is still how the files are laid out.
            pass
    seen: set[Path] = set()
    for library in libraries:
        install = library / "steamapps" / "common" / LMU_FOLDER
        if install in seen:
            continue
        seen.add(install)
        if install.is_dir():
            return install
    return None


def plugin_variables_path(install: Path) -> Path:
    return install / "UserData" / "player" / "CustomPluginVariables.json"


def describe_plugin_file(path: Path | None) -> str:
    """Summarise CustomPluginVariables.json, including the leading-space Enabled key."""
    if path is None:
        return "CustomPluginVariables.json: Le Mans Ultimate install not found"
    if not path.is_file():
        return f"CustomPluginVariables.json: not found at {path}"
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError) as exc:
        return f"CustomPluginVariables.json: unreadable ({exc})"
    if not isinstance(data, dict) or not data:
        return f"CustomPluginVariables.json: empty ({path}). That is normal; LMU_Data needs no plugin."
    parts = []
    for key, value in data.items():
        if isinstance(value, dict):
            if " Enabled" in value:
                enabled = value[" Enabled"]
            elif "Enabled" in value:
                enabled = value["Enabled"]
            else:
                enabled = "?"
            parts.append(f"{key}: Enabled={enabled}")
        else:
            parts.append(f"{key}: {value}")
    return "Plugins: " + "; ".join(parts)
