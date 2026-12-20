"""Read Studio user presets or prepare a separate, non-overwriting import draft."""
import json
import os
from pathlib import Path
import re
import sys


def default_studio_dir() -> Path:
    raw = os.environ.get("BAMBU_STUDIO_DIR")
    if raw:
        return Path(raw).expanduser()
    if sys.platform == "darwin":
        return Path("~/Library/Application Support/BambuStudio").expanduser()
    return Path("~/.config/BambuStudio").expanduser()


def catalog(root, filament_id=None):
    if root is None:
        roots = list((default_studio_dir() / "user").glob("*/filament"))
    else:
        roots = [root.expanduser()]
    if not roots or any(not p.is_dir() for p in roots):
        raise ValueError("Supply --root pointing to a Studio filament directory")
    results = []
    for folder in sorted(roots):
        for path in sorted(folder.rglob("*.json")):
            preset = json.loads(path.read_text(encoding="utf-8-sig"))
            fid = preset.get("filament_id")
            if not fid or not preset.get("name") or (filament_id and fid != filament_id):
                continue
            results.append({k: preset.get(k) for k in (
                "filament_id", "name", "filament_type", "filament_vendor",
                "compatible_printers", "inherits",
            )})
    return results


def mapping(presets):
    names = {}
    for preset in presets:
        fid = preset["filament_id"]
        name = preset["name"].split(" @", 1)[0].strip()
        if names.setdefault(fid, name) != name:
            raise ValueError(f"Conflicting names for {fid}; narrow --root or resolve manually")
    return names


def draft(base, name, fid, vendor, out):
    data = json.loads(base.read_text(encoding="utf-8-sig"))
    if (data.get("from") != "User" or data.get("inherits") != ""
            or not data.get("filament_type") or not data.get("compatible_printers")):
        raise ValueError("Use a flattened user preset for the intended printer")
    if not re.fullmatch(r"P[0-9a-fA-F]{7}", fid) or fid == data.get("filament_id"):
        raise ValueError("Expected a distinct, verified Studio custom filament ID")
    if not vendor.strip() or not name.strip() or out.suffix.lower() != ".json":
        raise ValueError("Specify name, vendor and a new .json output")
    for key in ("setting_id", "base_id", "user_id", "sync_info"):
        data.pop(key, None)
    data.update(name=name, filament_id=fid, filament_settings_id=[name], filament_vendor=[vendor])
    with out.open("x", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return {"draft": name, "imported": False}
