"""Read Bambu 3MF metadata and check local slices and live HA snapshots offline."""
import hashlib
import json
import math
import re
import xml.etree.ElementTree as ET
from zipfile import ZipFile


def metadata(node):
    return {m.get("key"): m.get("value") for m in node.findall("metadata") if m.get("key")}


def read_xml(z, name):
    if z.getinfo(name).file_size > 32 * 1024**2:
        raise ValueError(f"Oversized metadata: {name}")
    return ET.fromstring(z.read(name))


def inspect(path):
    with ZipFile(path) as z:
        cfg = json.loads(z.read("Metadata/project_settings.config"))
        model = read_xml(z, "Metadata/model_settings.config")
        objects = {}
        for obj in model.findall("object"):
            attrs = metadata(obj)
            slots = {attrs.get("extruder", "1")}
            slots.update(metadata(p).get("extruder") for p in obj.findall("part"))
            objects[obj.get("id")] = {
                "name": attrs.get("name"), "declared_slots": sorted(int(s) for s in slots if s and int(s) > 0)
            }
        plates = []
        for plate in model.findall("plate"):
            attrs = metadata(plate)
            plates.append({"plate": attrs.get("plater_id"), "name": attrs.get("plater_name"),
                           "instances": [objects[metadata(i)["object_id"]] for i in plate.findall("model_instance")]})
        return {"settings": {k: cfg.get(k) for k in (
            "printer_model", "nozzle_diameter", "curr_bed_type", "layer_height", "wall_loops",
            "sparse_infill_density", "enable_support", "support_type", "support_interface_filament",
            "filament_colour", "filament_settings_id", "filament_ids", "different_settings_to_system"
        )}, "plates": plates}


def validate(path, plate=0):
    if plate < 0:
        raise ValueError("Invalid plate")
    with ZipFile(path) as z:
        if len(set(z.namelist())) != len(z.namelist()) or z.testzip():
            raise ValueError("Corrupt or ambiguous ZIP")
        root = read_xml(z, "Metadata/slice_info.config")
        warnings = [w.attrib for w in root.iter() if w.tag.lower() in ("warning", "error")]
        if warnings:
            raise ValueError(f"Slicer warnings/errors: {warnings}")
        results = []
        files = set()
        for node in root.findall("plate"):
            attrs = metadata(node)
            idx = int(attrs["index"])
            name = f"Metadata/plate_{idx}.gcode"
            if idx < 1 or name in files or (plate and idx != plate):
                raise ValueError("Unexpected or duplicate plate")
            files.add(name)
            if attrs.get("outside") not in ("false", "0") or any(
                o.get("skipped") in ("true", "1") for o in node.findall("object")
            ):
                raise ValueError(f"Plate {idx}: outside, skipped or unknown placement")
            filaments = []
            for f in node.findall("filament"):
                grams = float(f.attrib["used_g"])
                if not math.isfinite(grams) or grams < 0:
                    raise ValueError("Invalid filament weight")
                if grams or f.get("directly_used") == "true":
                    filaments.append(f.attrib)
            if not filaments or not z.getinfo(name).file_size:
                raise ValueError(f"Plate {idx}: missing extrusion or G-code")
            digest = hashlib.md5(usedforsecurity=False)
            extrudes = False
            with z.open(name) as gcode:
                for line in gcode:
                    digest.update(line)
                    if not extrudes and re.match(rb"^\s*G0?[123]\s+[^;]*\bE[0-9.]", line):
                        extrudes = True
            if not extrudes:
                raise ValueError(f"Plate {idx}: no extrusion moves")
            if name + ".md5" in z.namelist() and digest.hexdigest() != z.read(name + ".md5").decode().strip().lower():
                raise ValueError(f"Plate {idx}: G-code checksum mismatch")
            results.append({"plate": idx, "seconds": attrs.get("prediction"), "grams": attrs.get("weight"),
                            "support": attrs.get("support_used"), "filaments": filaments})
        if not files or files != {p for p in z.namelist() if p.lower().endswith(".gcode")}:
            raise ValueError("G-code and slice metadata disagree")
    sha = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024**2), b""):
            sha.update(block)
    return {"sha256": sha.hexdigest(), "plates": results}


def preflight(report, snapshot):
    blockers = []
    expected = {"print_status": ("idle", "finish"), "hms_errors": ("off",),
                "print_error": ("off",), "sd_card_status": ("normal",)}
    for key, allowed in expected.items():
        if snapshot.get(key) not in allowed:
            blockers.append(key)
    mapping = snapshot.get("ams_mapping")
    trays = snapshot.get("trays")
    if not isinstance(mapping, list) or not isinstance(trays, dict):
        return blockers + ["missing AMS mapping or trays"]
    used = set()
    slots = set()
    for f in report["plates"][0]["filaments"]:
        i = int(f["id"]) - 1
        slot = mapping[i] if 0 <= i < len(mapping) else None
        if type(slot) is not int or slot < 0 or slot in slots or i in used:
            blockers.append(f"filament {i+1}: invalid or duplicate slot")
            continue
        used.add(i)
        slots.add(slot)
        tray = trays.get(str(slot)) or {}
        if tray.get("empty") is not False or tray.get("unknown"):
            blockers.append(f"slot {slot}: unavailable")
        for key, src in (("type", "type"), ("color", "color"), ("filament_id", "tray_info_idx")):
            a, b = tray.get(key), f.get(src)
            if key == "color":
                a, b = (str(c).upper().lstrip("#")[:6] for c in (a, b))
                if not re.fullmatch("[0-9A-F]{6}", a):
                    a = None
            if not a or a != b:
                blockers.append(f"slot {slot}: check {key}")
        grams = tray.get("remaining_weight_g")
        if type(grams) not in (int, float) or not math.isfinite(grams) or grams < float(f["used_g"]):
            blockers.append(f"slot {slot}: low or unknown remaining weight")
    if any(i not in used and v != -1 for i, v in enumerate(mapping)):
        blockers.append("unused mapping must be -1")
    return blockers
