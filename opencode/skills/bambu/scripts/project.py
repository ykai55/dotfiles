"""Read Bambu 3MF metadata and check local slices and live HA snapshots offline."""
import hashlib
import json
import math
import re
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from thumbnail import has_thumbnail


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
            pid = attrs.get("plater_id")
            plates.append({"plate": pid, "name": attrs.get("plater_name"),
                           "has_thumbnail": has_thumbnail(z, pid),
                           "instances": [objects[metadata(i)["object_id"]] for i in plate.findall("model_instance")]})
        project_meta = {}
        stale_origin = []
        if "3D/3dmodel.model" in z.namelist():
            mroot = read_xml(z, "3D/3dmodel.model")
            for m in mroot.findall("{*}metadata"):
                k = m.attrib.get("name")
                if k in ("Title", "Description", "ProfileTitle", "ProfileDescription", "Designer", "ModificationDate"):
                    project_meta[k] = m.text or ""
                if k in ("DesignModelId", "DesignProfileId", "Designer", "DesignerUserId", "ProfileUserId", "ProfileUserName"):
                    stale_origin.append(k)
        return {"settings": {k: cfg.get(k) for k in (
            "printer_model", "nozzle_diameter", "curr_bed_type", "layer_height", "wall_loops",
            "sparse_infill_density", "enable_support", "support_type", "support_interface_filament",
            "filament_colour", "filament_settings_id", "filament_ids", "different_settings_to_system"
        )}, "metadata": project_meta, "stale_origin_keys": sorted(set(stale_origin)), "plates": plates}


def validate(path, plate=0):
    if plate < 0:
        raise ValueError("Invalid plate")
    with ZipFile(path) as z:
        names = z.namelist()
        if len(set(names)) != len(names) or z.testzip():
            raise ValueError("Corrupt or ambiguous ZIP")
        project_cfg = {}
        if "Metadata/project_settings.config" in names:
            project_cfg = json.loads(z.read("Metadata/project_settings.config"))
            start_gcode = project_cfg.get("machine_start_gcode")
            if isinstance(start_gcode, str) and (
                not re.search(r"\bG28\b", start_gcode)
                or not re.search(r"\bM(?:10[49]|1[49]0)\b", start_gcode)
            ):
                raise ValueError("Truncated or stub machine_start_gcode")
        printer_model = str(project_cfg.get("printer_model") or "")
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
            has_home = False
            max_nozzle_temp = 0.0
            has_bed_heat = False
            max_bed_temp = 0.0
            has_ams_load = False
            has_layer_progress = False
            with z.open(name) as gcode:
                for line in gcode:
                    digest.update(line)
                    if not has_layer_progress and (b"; CHANGE_LAYER" in line or b"; layer num/" in line):
                        has_layer_progress = True
                    code_part = line.split(b";", 1)[0]
                    if not code_part.strip():
                        continue
                    if not extrudes and re.match(rb"^\s*G0?[123]\s+.*\bE[0-9.]", code_part):
                        extrudes = True
                    if not has_home and re.match(rb"^\s*G28(?:\s|$)", code_part):
                        has_home = True
                    if not has_ams_load and re.match(rb"^\s*M620(?:\s|$)", code_part):
                        has_ams_load = True
                    if not has_layer_progress and re.match(rb"^\s*M73(?:\s|$)", code_part):
                        has_layer_progress = True
                    m_nozzle = re.match(rb"^\s*M10[49]\b.*\bS(\d+(?:\.\d+)?)", code_part)
                    if m_nozzle:
                        temp = float(m_nozzle.group(1))
                        if temp > max_nozzle_temp:
                            max_nozzle_temp = temp
                    m_bed = re.match(rb"^\s*M1[49]0\b.*\bS(\d+(?:\.\d+)?)", code_part)
                    if m_bed:
                        has_bed_heat = True
                        temp = float(m_bed.group(1))
                        if temp > max_bed_temp:
                            max_bed_temp = temp
            if not extrudes:
                raise ValueError(f"Plate {idx}: no extrusion moves")
            if not has_home:
                raise ValueError(f"Plate {idx}: missing homing command (G28)")
            if max_nozzle_temp < 150.0:
                raise ValueError(f"Plate {idx}: missing nozzle heating (M104/M109 >= 150C)")
            if not has_bed_heat:
                raise ValueError(f"Plate {idx}: missing bed heating command (M140/M190)")
            load_times = []
            for f in filaments:
                if f.get("total_load_time") is not None:
                    load_times.append(float(f["total_load_time"]))
            if load_times and max(load_times) <= 0.0 and not has_ams_load:
                raise ValueError(f"Plate {idx}: missing AMS load (M620) and total_load_time is 0")
            if printer_model.startswith("Bambu Lab") and any(f.get("tray_info_idx") for f in filaments) and not has_ams_load:
                raise ValueError(f"Plate {idx}: Bambu slice missing filament load command (M620)")
            if name + ".md5" in names and digest.hexdigest() != z.read(name + ".md5").decode().strip().lower():
                raise ValueError(f"Plate {idx}: G-code checksum mismatch")
            results.append({
                "plate": idx, "seconds": attrs.get("prediction"), "grams": attrs.get("weight"),
                "support": attrs.get("support_used"), "filaments": filaments,
                "checks": {
                    "has_home": has_home,
                    "max_nozzle_temp": max_nozzle_temp,
                    "has_bed_heat": has_bed_heat,
                    "max_bed_temp": max_bed_temp,
                    "has_ams_load": has_ams_load,
                    "has_layer_progress": has_layer_progress,
                    "has_thumbnail": has_thumbnail(z, idx),
                },
            })
        if not files or files != {p for p in names if p.lower().endswith(".gcode")}:
            raise ValueError("G-code and slice metadata disagree")
    sha = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024**2), b""):
            sha.update(block)
    report = {"sha256": sha.hexdigest(), "plates": results}
    if printer_model:
        report["printer_model"] = printer_model
    if project_cfg.get("curr_bed_type"):
        report["curr_bed_type"] = project_cfg["curr_bed_type"]
    return report


def preflight(report, snapshot):
    blockers = []
    if not report["plates"][0]["checks"]["has_thumbnail"]:
        blockers.append("Missing or invalid plate thumbnail; run package and revalidate")
    status = snapshot.get("print_status")
    status_ok = status in ("idle", "finish") or (
        status == "failed" and snapshot.get("current_stage") == "idle"
    )
    if not status_ok:
        blockers.append("print_status")
    if snapshot.get("hms_errors") != "off" and not (
        snapshot.get("hms_errors") == "on" and snapshot.get("ignore_hms") is True
    ):
        blockers.append("hms_errors")
    for key, allowed in (("print_error", ("off",)), ("sd_card_status", ("normal",))):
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
        used_g = float(f["used_g"])
        if type(grams) in (int, float) and math.isfinite(grams):
            if grams < used_g:
                blockers.append(f"slot {slot}: low remaining weight")
        elif (tray.get("remain_enabled") is True
              and type(tray.get("remain")) in (int, float)
              and math.isfinite(tray["remain"])
              and 0 <= tray["remain"] <= 100):
            # Conservative RFID estimate: 1 kg standard spool with 20% safety margin (8 g per 1%)
            if tray["remain"] < 5 or tray["remain"] * 8.0 < used_g:
                blockers.append(f"slot {slot}: low remaining weight")
        elif tray.get("user_confirmed_sufficient") is True:
            pass
        else:
            blockers.append(f"slot {slot}: no RFID/weight reading (confirm sufficient filament)")
    if any(i not in used and v != -1 for i, v in enumerate(mapping)):
        blockers.append("unused mapping must be -1")
    return blockers
