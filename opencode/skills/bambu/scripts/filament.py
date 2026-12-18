"""Read Studio user presets or prepare a separate, non-overwriting import draft."""
import argparse
import json
from pathlib import Path
import re


def catalog(root, filament_id=None):
    if root is None:
        roots = list(Path("~/.config/BambuStudio/user").expanduser().glob("*/filament"))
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest="command", required=True)
    for action in ("list", "mapping"):
        cmd = cmds.add_parser(action)
        cmd.add_argument("--root", type=Path)
        cmd.add_argument("--id")
    cmd = cmds.add_parser("draft")
    cmd.add_argument("base", type=Path)
    cmd.add_argument("--name", required=True)
    cmd.add_argument("--vendor", required=True)
    cmd.add_argument("--id", required=True)
    cmd.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.command == "draft":
            result = draft(args.base, args.name, args.id, args.vendor, args.out)
        else:
            result = catalog(args.root, args.id)
            if args.command == "mapping":
                result = mapping(result)
        print(json.dumps(result, ensure_ascii=False))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
