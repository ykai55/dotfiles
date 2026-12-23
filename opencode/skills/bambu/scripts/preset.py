"""Flatten Bambu Studio presets and build projects from STL or 3MF."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile, is_zipfile

from config import load_config
import slicer as slicer_mod

KINDS = ("machine", "process", "filament")

# Extra per-filament keys present in exported project_settings.config beyond the filament JSON itself.
EXTRA_FILAMENT_KEYS = {
    "filament_settings_id", "filament_ids", "filament_colour", "filament_multi_colour",
    "default_filament_colour", "filament_colour_type", "filament_diameter_map",
    "filament_map", "filament_nozzle_map", "filament_volume_map",
    "filament_self_index", "filament_change_length_nc", "filament_idle_travel_cooling_enabled",
    "filament_prime_tower_speed_factor_curve", "filament_retract_length_toolchange",
    "filament_retract_restart_extra_toolchange", "close_optional_fan_first_x_layers",
    "enable_overhang_bridge_fan", "enable_pressure_advance", "first_x_layer_optional_fan_speed",
    "first_x_layer_part_fan_speed", "ironing_fan_speed", "min_temperature_when_ec",
    "optional_cooling_fan_speed", "optional_fan_full_speed_layer",
    "overhang_threshold_participating_cooling", "pressure_advance",
}

# Paint color hex codes used by Bambu Studio on mesh triangles (slot 1..8)
_PAINT_SLOT_CODES = {
    "4": 1, "8": 2, "0C": 3, "1C": 4, "2C": 5, "3C": 6, "4C": 7, "5C": 8,
}


def default_studio_dir(explicit: Path | str | None = None) -> Path:
    raw = explicit or os.environ.get("BAMBU_STUDIO_DIR")
    if raw:
        return Path(raw).expanduser()
    if sys.platform == "darwin":
        return Path("~/Library/Application Support/BambuStudio").expanduser()
    return Path("~/.config/BambuStudio").expanduser()


def _iter_preset_dirs(kind: str, studio_dir: Path, vendor: str = "BBL") -> list[Path]:
    if kind not in KINDS:
        raise ValueError(f"Unsupported preset kind: {kind}")
    dirs = []
    sys_dir = studio_dir / "system" / vendor / kind
    if sys_dir.is_dir():
        dirs.append(sys_dir)
    elif sys.platform == "darwin":
        app_sys = Path("/Applications/BambuStudio.app/Contents/Resources/profiles") / vendor / kind
        if app_sys.is_dir():
            dirs.append(app_sys)
    user_root = studio_dir / "user"
    if user_root.is_dir():
        for user_dir in sorted(user_root.glob(f"*/{kind}")):
            if user_dir.is_dir():
                dirs.append(user_dir)
    return dirs


def load_index(kind: str, studio_dir: Path | None = None, vendor: str = "BBL") -> dict[str, dict]:
    root = default_studio_dir(studio_dir)
    dirs = _iter_preset_dirs(kind, root, vendor)
    if not dirs:
        raise ValueError(f"No Bambu Studio {kind} preset directory found under {root}")
    index: dict[str, dict] = {}
    for folder in dirs:
        for path in sorted(folder.rglob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            name = data.get("name")
            if isinstance(name, str) and name:
                index[name] = data
            index.setdefault(path.stem, data)
    return index


def flatten(name: str, index: dict[str, dict], kind: str | None = None, _seen: frozenset[str] = frozenset()) -> dict:
    if name in _seen:
        raise ValueError(f"Cyclic preset inheritance involving {name!r}")
    if name not in index:
        raise ValueError(f"Preset not found: {name!r}")
    raw = index[name]
    seen = _seen | {name}
    out: dict = {}
    parent = raw.get("inherits")
    if isinstance(parent, str) and parent:
        out.update(flatten(parent, index, kind=None, _seen=seen))
    includes = raw.get("include") or []
    if isinstance(includes, str):
        includes = [includes]
    for inc in includes:
        if isinstance(inc, str) and inc:
            out.update(flatten(inc, index, kind=None, _seen=seen))
    for k, v in raw.items():
        if k not in ("inherits", "include"):
            out[k] = v
    if kind:
        out.setdefault("type", kind)
    return out


def resolve_filament_name(spec: str, index: dict[str, dict], machine_name: str | None = None) -> str:
    """Resolve a filament preset by exact name, or by filament_id (+ optional machine match)."""
    if spec in index:
        return spec
    matches = []
    seen_names = set()
    for data in index.values():
        name = data.get("name")
        if not name or name in seen_names:
            continue
        if data.get("filament_id") != spec:
            continue
        seen_names.add(name)
        compat = data.get("compatible_printers") or []
        if machine_name and compat and machine_name not in compat:
            continue
        matches.append(name)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ValueError(f"Ambiguous filament ID {spec!r}: {', '.join(sorted(matches)[:5])}")
    raise ValueError(f"Filament preset or ID not found: {spec!r}")


def list_presets(kind: str, studio_dir: Path | None = None, match: str | None = None,
                 compatible_with: str | None = None) -> list[dict]:
    index = load_index(kind, studio_dir)
    seen = set()
    items = []
    needle = match.lower() if match else None
    for data in index.values():
        name = data.get("name")
        if not name or name in seen:
            continue
        seen.add(name)
        if str(data.get("instantiation", "")).lower() == "false":
            continue
        if needle and needle not in name.lower() and needle != str(data.get("filament_id", "")).lower():
            continue
        compat = data.get("compatible_printers") or []
        if compatible_with and compat and compatible_with not in compat:
            continue
        entry = {"name": name, "from": data.get("from")}
        if data.get("filament_id"):
            entry["filament_id"] = data["filament_id"]
        if data.get("filament_type"):
            entry["filament_type"] = data["filament_type"]
        if data.get("printer_model"):
            entry["printer_model"] = data["printer_model"]
        items.append(entry)
    return sorted(items, key=lambda x: x["name"])


def export_flattened(kind: str, name: str, out: Path, studio_dir: Path | None = None,
                     machine: str | None = None) -> dict:
    if out.suffix.lower() != ".json":
        raise ValueError("Output path must end with .json")
    index = load_index(kind, studio_dir)
    resolved = resolve_filament_name(name, index, machine) if kind == "filament" else name
    flat = flatten(resolved, index, kind=kind)
    out = out.expanduser()
    with out.open("x", encoding="utf-8") as fh:
        json.dump(flat, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    return {"output": str(out), "kind": kind, "name": resolved, "keys": len(flat)}


def _parse_override(expr: str) -> tuple[str, object]:
    if "=" not in expr:
        raise ValueError(f"Expected KEY=VALUE override, got {expr!r}")
    key, raw = expr.split("=", 1)
    key = key.strip()
    if not key:
        raise ValueError(f"Empty key in override {expr!r}")
    # Accept JSON literals for lists/dicts if explicitly framed; keep Bambu string values as strings.
    val = raw.strip()
    if (val.startswith("[") and val.endswith("]")) or (val.startswith("{") and val.endswith("}")):
        return key, json.loads(val)
    return key, val


def _max_used_slot(z: ZipFile) -> int:
    max_slot = 1
    if "Metadata/model_settings.config" in z.namelist():
        root = ET.fromstring(z.read("Metadata/model_settings.config"))
        for m in root.iter("metadata"):
            if m.get("key") == "extruder":
                try:
                    val = int(m.get("value", "0"))
                except ValueError:
                    continue
                if val > max_slot:
                    max_slot = val
    for name in z.namelist():
        if name.startswith("3D/") and name.endswith(".model"):
            data = z.read(name).decode("utf-8", errors="ignore")
            for code in set(re.findall(r'paint_color="([0-9A-Fa-f]+)"', data)):
                slot = _PAINT_SLOT_CODES.get(code.upper())
                if slot and slot > max_slot:
                    max_slot = slot
    return max_slot


def _normalize_color(color: str) -> str:
    clean = color.strip().lstrip("#").upper()
    if not re.fullmatch(r"[0-9A-F]{6}", clean):
        raise ValueError(f"Expected #RRGGBB hex color, got {color!r}")
    return "#" + clean


def _normalize_exported_settings(ps: dict, machine: dict, sample_filament: dict,
                                 n_target: int, modified_process_keys: list[str]) -> dict:
    # 1. Trim stale trailing filament slots if the source 3MF had more slots than n_target.
    old_n = len(ps.get("filament_settings_id") or [])
    if old_n > n_target:
        fil_keys = set(sample_filament.keys()) | EXTRA_FILAMENT_KEYS
        for k, v in list(ps.items()):
            if not isinstance(v, list):
                continue
            if k == "different_settings_to_system":
                tail = [v[-1]] if len(v) > old_n + 1 else []
                ps[k] = [v[0]] + v[1:1 + n_target] + tail
            elif k == "flush_volumes_matrix":
                if len(v) == 2 * old_n * old_n:
                    m1 = [v[r * old_n + c] for r in range(n_target) for c in range(n_target)]
                    off = old_n * old_n
                    m2 = [v[off + r * old_n + c] for r in range(n_target) for c in range(n_target)]
                    ps[k] = m1 + m2
                elif len(v) == old_n * old_n:
                    ps[k] = [v[r * old_n + c] for r in range(n_target) for c in range(n_target)]
            elif k == "flush_volumes_vector" and len(v) == 2 * old_n:
                ps[k] = v[:2 * n_target]
            elif k == "filament_self_index":
                stride = sum(1 for x in v if str(x) == "1") or 1
                ps[k] = [str(i) for i in range(1, n_target + 1) for _ in range(stride)]
            elif k in fil_keys:
                if len(v) == old_n:
                    ps[k] = v[:n_target]
                elif len(v) > old_n:
                    f_val = sample_filament.get(k)
                    stride = (len(f_val) if isinstance(f_val, list) and f_val
                              else (len(v) // old_n if len(v) % old_n == 0 else 1))
                    if len(v) >= stride * n_target:
                        ps[k] = v[:stride * n_target]

    # 2. Align dual/multi-nozzle hardware arrays when converting from single-nozzle projects.
    nozzles = machine.get("nozzle_diameter")
    n_ext = len(nozzles) if isinstance(nozzles, list) else 1
    n_fil = len(ps.get("filament_settings_id") or [])
    if n_ext > 1:
        nozzle_d = [str(x) for x in nozzles]
        ps["extruder_nozzle_count"] = ["1"] * n_ext
        ps["extruder_nozzle_diameter"] = nozzle_d
        ps["extruder_nozzle_slot"] = [str(i) for i in range(n_ext)]
        ps["extruder_nozzle_volume_type"] = ["Standard"] * n_ext
        ps["extruder_nozzle_stats"] = ["Standard#1"] * n_ext
        ps["extruder_nozzle_stats_new"] = ["Standard#1"] * n_ext
        ps["nozzle_volume_type"] = ["Standard"] * n_ext
        ps["filament_diameter_map"] = [nozzle_d[0]] * n_fil
        ps["filament_map"] = ["1"] * n_fil
        ps["filament_nozzle_map"] = ["0"] * n_fil
        ps["filament_volume_map"] = ["0"] * n_fil
        ps.setdefault("filament_map_mode", "Auto For Flush")

    # 3. Register modified process keys in different_settings_to_system[0] so Desktop keeps them.
    if modified_process_keys:
        diff = ps.get("different_settings_to_system")
        if not isinstance(diff, list) or not diff:
            diff = [""] * (n_fil + 2)
        existing = [k for k in diff[0].split(";") if k]
        merged = sorted(set(existing) | set(modified_process_keys))
        diff[0] = ";".join(merged)
        ps["different_settings_to_system"] = diff
    return ps


def _sanitize_project(src: Path, dest: Path):
    with ZipFile(src) as zin, ZipFile(dest, "w", ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            name = item.filename
            if name == "Metadata/slice_info.config" or name.lower().endswith((".gcode", ".gcode.md5")):
                continue
            data = zin.read(item)
            if name == "Metadata/project_settings.config":
                settings = json.loads(data)
                for k, v in settings.items():
                    if k.endswith("_gcode"):
                        settings[k] = [""] * len(v) if isinstance(v, list) else ""
                data = json.dumps(settings, ensure_ascii=False).encode()
            zout.writestr(item, data)


def retarget(
    src: Path,
    out: Path,
    machine_name: str,
    process_name: str,
    filament_specs: list[str],
    *,
    colors: list[str] | None = None,
    bed_type: str | None = None,
    overrides: list[str] | None = None,
    studio_dir: Path | None = None,
    slicer_exe: str | None = None,
    config_path: str | None = None,
) -> dict:
    src = src.expanduser().resolve()
    out = out.expanduser().resolve()
    if not src.is_file():
        raise ValueError(f"Source file not found: {src}")
    is_stl = src.suffix.lower() == ".stl"
    if not is_stl and src.suffix.lower() != ".3mf":
        raise ValueError("Expected an STL or 3MF source")
    if is_stl and is_zipfile(src):
        raise ValueError("ZIP archive disguised as STL")
    if out.suffix.lower() != ".3mf" or out.name.endswith(".gcode.3mf"):
        raise ValueError("Output must be a project .3mf filename (not .gcode.3mf)")
    if out.exists():
        raise ValueError(f"Output already exists; choose a new path: {out}")
    if not filament_specs:
        raise ValueError("Specify at least one filament preset")
    if colors and len(colors) != len(filament_specs):
        raise ValueError("Number of --colors must match number of --filaments")

    max_slot = 1
    if not is_stl:
        if not is_zipfile(src):
            raise ValueError("Invalid 3MF archive")
        with ZipFile(src) as z:
            max_slot = _max_used_slot(z)
    if len(filament_specs) < max_slot:
        raise ValueError(
            f"Source 3MF references filament slot {max_slot}, but only {len(filament_specs)} "
            "filament(s) were supplied"
        )

    m_idx = load_index("machine", studio_dir)
    p_idx = load_index("process", studio_dir)
    f_idx = load_index("filament", studio_dir)

    machine = flatten(machine_name, m_idx, kind="machine")
    base_process = flatten(process_name, p_idx, kind="process")
    process = dict(base_process)

    modified_process_keys: list[str] = []
    if bed_type:
        process["curr_bed_type"] = bed_type
    for expr in overrides or []:
        k, v = _parse_override(expr)
        base_val = base_process.get(k)
        if isinstance(base_val, list) and not isinstance(v, list):
            v = [v] * len(base_val)
        process[k] = v
        if base_val != v:
            modified_process_keys.append(k)

    resolved_filaments = []
    for i, spec in enumerate(filament_specs):
        fname = resolve_filament_name(spec, f_idx, machine_name)
        fdata = flatten(fname, f_idx, kind="filament")
        if colors:
            fdata["filament_colour"] = [_normalize_color(colors[i])]
        resolved_filaments.append((fname, fdata))

    cfg = load_config(config_path)
    slicer = slicer_mod.resolve_slicer(slicer_exe, cfg)
    out.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        tdir = Path(tmp)
        source = src
        if not is_stl:
            source = tdir / "sanitized.3mf"
            _sanitize_project(src, source)

        mp = tdir / "machine.json"
        pp = tdir / "process.json"
        mp.write_text(json.dumps(machine, ensure_ascii=False), encoding="utf-8")
        pp.write_text(json.dumps(process, ensure_ascii=False), encoding="utf-8")
        fps = []
        for idx, (_, fdata) in enumerate(resolved_filaments, 1):
            fp = tdir / f"filament_{idx}.json"
            fp.write_text(json.dumps(fdata, ensure_ascii=False), encoding="utf-8")
            fps.append(str(fp))

        raw_name = "raw_retargeted.3mf"
        cmd = [
            slicer,
            "--load-settings", f"{mp};{pp}",
            "--load-filaments", ";".join(fps),
            "--outputdir", str(tdir),
            "--export-3mf", raw_name,
            str(source),
        ]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if proc.returncode != 0 or not (tdir / raw_name).is_file():
            raise ValueError(f"Slicer retarget failed (rc={proc.returncode})")

        raw_path = tdir / raw_name
        staged = tdir / "normalized.3mf"
        with ZipFile(raw_path) as zin, ZipFile(staged, "w", ZIP_DEFLATED) as zout:
            if "Metadata/project_settings.config" not in zin.namelist():
                raise ValueError("Exported project is missing project settings")
            for item in zin.infolist():
                if item.filename != "Metadata/project_settings.config":
                    zout.writestr(item, zin.read(item.filename))
                    continue
                ps = json.loads(zin.read(item.filename))
                ps = _normalize_exported_settings(
                    ps, machine, resolved_filaments[0][1], len(resolved_filaments), modified_process_keys
                )
                start_gcode = str(ps.get("machine_start_gcode") or "")
                if not re.search(r"\bG28\b", start_gcode) or not re.search(r"\bM(?:10[49]|1[49]0)\b", start_gcode):
                    raise ValueError("Exported project has truncated or stub machine_start_gcode")
                zout.writestr(item, json.dumps(ps, ensure_ascii=False, indent=4))

        os.link(staged, out)

    return {
        "output": str(out),
        "printer_model": ps.get("printer_model"),
        "printer_settings_id": ps.get("printer_settings_id"),
        "print_settings_id": ps.get("print_settings_id"),
        "curr_bed_type": ps.get("curr_bed_type"),
        "filaments": [
            {"slot": i, "name": n, "filament_id": d.get("filament_id"),
             "color": (ps.get("filament_colour") or [None] * len(resolved_filaments))[i - 1]}
            for i, (n, d) in enumerate(resolved_filaments, 1)
        ],
        "modified_process_keys": sorted(set(modified_process_keys)),
        "machine_start_gcode_bytes": len(str(ps.get("machine_start_gcode") or "")),
    }
