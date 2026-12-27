"""Bambu live queries and guarded controls through Home Assistant MCP."""
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
import urllib.request

import config
import filament
import ftps
import project


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class HomeAssistant:
    """Streamable HTTP; never pass the private endpoint to a child process or proxy."""

    def __init__(self, cfg):
        path = cfg.get("ha_mcp_url_file", "~/.config/opencode/secrets/ha-mcp-url")
        self.url = Path(path).expanduser().read_text().strip()
        self.client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
        self.headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        self.seq = 0
        info = self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "bambu", "version": "1"}})
        self.headers["MCP-Protocol-Version"] = info["protocolVersion"]
        self.rpc("notifications/initialized", {}, notify=True)

    def rpc(self, method, params, notify=False):
        packet = {"jsonrpc": "2.0", "method": method, "params": params}
        self.seq += 1
        if not notify:
            packet["id"] = self.seq
        req = urllib.request.Request(self.url, data=json.dumps(packet).encode(), headers=self.headers)
        with self.client.open(req, timeout=18) as response:
            if session := response.headers.get("Mcp-Session-Id"):
                self.headers["Mcp-Session-Id"] = session
            if notify:
                return
            if response.headers.get_content_type() == "text/event-stream":
                for line in response:
                    if line.startswith(b"data:"):
                        msg = json.loads(line[5:])
                        if msg.get("id") == self.seq:
                            break
                else:
                    raise ValueError("MCP stream ended without a result")
            else:
                msg = json.load(response)
        if msg.get("id") != self.seq or "error" in msg:
            raise ValueError(f"MCP {method} failed")
        return msg["result"]

    def call(self, name, **args):
        result = self.rpc("tools/call", {"name": name, "arguments": args})
        if result.get("isError"):
            raise ValueError(f"{name} failed; check HA permissions and entity availability")
        for block in result.get("content", []):
            if block["type"] == "image":
                return base64.b64decode(block["data"], validate=True)
        data = result.get("structuredContent") or json.loads(result["content"][0]["text"])
        if data.get("success") is False:
            raise ValueError(f"{name} failed; verify device state before any retry")
        return data

    def snapshot(self, prefix):
        if not re.fullmatch("[a-z0-9_]+", prefix):
            raise ValueError("Invalid HA entity prefix")
        template = """{% set ns=namespace(rows=[]) %}
{% for e in states if e.entity_id.split('.')[1].startswith('PREFIX_') %}
{% set key=e.entity_id.split('.')[1][PREFIX_LEN:] %}
{% if e.domain in ['binary_sensor','sensor','button','fan','light','select','camera'] and
key not in ['serial_number','ip_address','printer_name'] %}
{% set attrs=e.attributes.items() | selectattr('0','in',KEYS) | list %}
{% set ns.rows=ns.rows+[[e.domain,key,e.state,dict(attrs),
device_id(e.entity_id) if key.endswith('_drying') or key=='print_status' else none]] %}
{% endif %}{% endfor %}{{ ns.rows | to_json }}"""
        keys = ["unit_of_measurement", "percentage", "type", "name", "empty", "active",
                "unknown", "color", "filament_id", "remaining_weight_g", "remain", "remain_enabled",
                "Count", "code", "error", "ams_mapping"] + [f"{i}-Error" for i in range(1, 11)]
        template = template.replace("PREFIX_LEN", str(len(prefix) + 1)).replace("PREFIX", prefix)
        rows = self.call("ha_eval_template", template=template.replace("KEYS", json.dumps(keys)))["result"]
        if isinstance(rows, str):
            rows = json.loads(rows)
        return {f"{domain}.{key}": dict(state=value, attrs=attrs, device=device)
                for domain, key, value, attrs, device in rows}


def state(rows, key):
    return rows.get(key, {}).get("state")


def summary(rows, command):
    progress = {key: state(rows, "sensor." + key) for key in (
        "print_status", "task_name", "print_progress", "current_stage", "current_layer",
        "total_layer_count", "start_time", "end_time", "remaining_time", "active_nozzle")}
    progress["remaining_unit"] = rows.get("sensor.remaining_time", {}).get("attrs", {}).get("unit_of_measurement")
    progress["ams_mapping"] = rows.get("sensor.task_name", {}).get("attrs", {}).get("ams_mapping")
    errors = {name: state(rows, "binary_sensor." + name) for name in ("online", "hms_errors", "print_error")}
    for name in ("hms_errors", "print_error"):
        if errors[name] == "on":
            errors[name + "_details"] = rows["binary_sensor." + name]["attrs"]
    temps = {key.split(".")[1]: r["state"] for key, r in rows.items()
             if key.startswith("sensor.") and key.endswith("_temperature") and "ams_" not in key}
    if command == "errors":
        return errors
    if command == "progress":
        return progress
    if command == "temperature":
        return temps
    boxes = sorted({int(m[1]) for k in rows if (m := re.search(r"\.ams_(\d+)_", k))})
    drying = {}
    for n in boxes:
        prefix = f"ams_{n}_"
        drying[n] = {"drying": state(rows, "binary_sensor." + prefix + "drying")}
        for field in ("connected_nozzle", "humidity", "temperature", "remaining_drying_time", "status"):
            r = rows.get("sensor." + prefix + field, {})
            drying[n][field] = r.get("state")
            if unit := r.get("attrs", {}).get("unit_of_measurement"):
                drying[n][field + "_unit"] = unit
    if command == "drying":
        return drying
    try:
        names = filament.mapping(filament.catalog(None))
        notice = None
    except (OSError, ValueError, TypeError, AttributeError):
        names = {}
        notice = "Local filament catalog unavailable or ambiguous; using HA names"
    trays = {}
    external = {}
    for key, row in sorted(rows.items()):
        m = re.fullmatch(r"sensor\.ams_(\d+)_tray_([1-4])", key)
        if not m and not re.fullmatch(r"sensor\.externalspool\d*_external_spool", key):
            continue
        tray = dict(row["attrs"])
        if row["state"] in ("unknown", "unavailable") or tray.get("unknown"):
            tray = {"unknown": True, "state": row["state"]}
        elif tray.get("empty"):
            tray = {"empty": True}
        else:
            tray["name"] = names.get(tray.get("filament_id")) or tray.get("name") or row["state"]
            if not tray.get("remain_enabled") or tray.get("remain", -1) in (-1, "-1"):
                tray["remain"] = None
        if m:
            n, slot = map(int, m.groups())
            tray.update(ams=n, tray=slot)
            trays[str((n - 1) * 4 + slot - 1)] = tray
        else:
            external[key.split(".")[1]] = tray
    ams = {"boxes": drying, "trays": trays, "external": external}
    if notice:
        ams["notice"] = notice
    if command == "ams":
        return ams
    return {**progress, **errors, **ams, "temperature": temps,
            "sd_card_status": state(rows, "sensor.sd_card_status"),
            "light": state(rows, "light.chamber_light"), "speed": state(rows, "select.printing_speed"),
            "fans": {k[4:]: v["attrs"].get("percentage", v["state"]) for k, v in rows.items()
                     if k.startswith("fan.")}}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def service_plan(args, rows, cfg):
    cmd = args.command
    prefix = cfg["ha_entity_prefix"]
    require(state(rows, "binary_sensor.online") == "on", "Printer offline or unknown")
    status = state(rows, "sensor.print_status")
    data = {}
    if cmd in ("pause", "resume", "stop"):
        allowed = {"pause": ("running",), "resume": ("pause",), "stop": ("running", "pause", "prepare")}
        require(status in allowed[cmd], "Unexpected job state")
        task = state(rows, "sensor.task_name")
        require(task and task not in ("unknown", "unavailable") and args.task == task, "Task changed or unknown")
        if args.started:
            require(state(rows, "sensor.start_time") == args.started, "Job start time changed")
        if cmd == "resume":
            require(all(state(rows, "binary_sensor." + k) == "off" for k in ("hms_errors", "print_error")),
                    "Resolve errors before resuming")
        domain, service, key = "button", "press", cmd
    elif cmd == "light":
        domain, service, key = "light", "turn_" + args.mode, "chamber_light"
    elif cmd == "fan":
        domain, service, key = "fan", "set_percentage", args.fan + "_fan"
        data["percentage"] = args.percent
    elif cmd == "speed":
        domain, service, key = "select", "select_option", "printing_speed"
        data["option"] = args.profile
    elif cmd == "dry":
        k = f"binary_sensor.ams_{args.ams}_drying"
        device = rows.get(k, {}).get("device")
        require(device and device != cfg["ha_device_id"], "AMS device unavailable")
        data["device_id"] = device
        if args.action == "start":
            require(status in ("idle", "finish") and state(rows, k) == "off", "Printer or AMS busy")
            require(all(state(rows, "binary_sensor." + x) == "off" for x in ("hms_errors", "print_error")),
                    "Printer errors or unknown state")
            require(args.temp and args.hours and args.safe_max, "Specify --temp, --hours and verified --safe-max")
            require(args.temp <= args.safe_max, "Above verified material/spool limit")
            loaded = False
            for slot in range(1, 5):
                tray = rows.get(f"sensor.ams_{args.ams}_tray_{slot}", {})
                attrs = tray.get("attrs", {})
                if attrs.get("empty") is True and tray.get("state") != "unavailable":
                    continue
                material = str(attrs.get("type", "")).upper()
                require(tray.get("state") not in (None, "unknown", "unavailable") and
                        attrs.get("empty") is False and not attrs.get("unknown") and
                        material not in ("", "NONE", "UNKNOWN", "N/A"), "Check all four AMS trays")
                require("PLA" not in material or args.temp <= 55, "PLA in AMS: maximum 55 C")
                loaded = True
            require(loaded, "AMS is empty")
            data.update(temp=args.temp, duration=args.hours, rotate_tray=False)
        else:
            require(state(rows, k) == "on", "AMS is not drying")
        return dict(domain="bambu_lab", service=args.action + "_filament_drying", data=data)
    else:
        raise ValueError("Unsupported control")
    require(state(rows, f"{domain}.{key}") not in (None, "unavailable"), "Control unavailable")
    return dict(domain=domain, service=service, entity_id=f"{domain}.{prefix}_{key}", data=data)


def print_plan(args, rows, cfg):
    report = project.validate(args.file, args.plate)
    snapshot = summary(rows, "status")
    snapshot["ams_mapping"] = [int(n) for n in args.mapping.split(",")]
    for item in args.remaining:
        slot, grams = item.split("=")
        tray = snapshot["trays"].get(slot)
        require(tray and tray.get("remaining_weight_g") is None, "Use weighed grams only for unknown slots")
        value = float(grams)
        require(math.isfinite(value) and value > 0, "Invalid measured weight")
        tray["remaining_weight_g"] = value
    for item in args.confirm_sufficient:
        for slot in (s.strip() for s in item.split(",") if s.strip()):
            tray = snapshot["trays"].get(slot)
            has_rfid = (tray and tray.get("remain_enabled") is True
                        and type(tray.get("remain")) in (int, float)
                        and math.isfinite(tray["remain"])
                        and 0 <= tray["remain"] <= 100)
            require(tray and tray.get("remaining_weight_g") is None and not has_rfid,
                    "Use --confirm-sufficient only for slots without RFID/weight readings")
            tray["user_confirmed_sufficient"] = True
    if args.ignore_hms:
        require(snapshot.get("hms_errors") == "on" and snapshot.get("print_error") == "off",
                "Use --ignore-hms only for non-blocking active HMS warnings")
        snapshot["ignore_hms"] = True
    blockers = project.preflight(report, snapshot)
    if snapshot["online"] != "on":
        blockers.append("offline")
    if not snapshot["boxes"] or any(box["drying"] != "off" for box in snapshot["boxes"].values()):
        blockers.append("AMS drying or unknown")
    if not cfg.get("ha_device_id") or rows["sensor.print_status"]["device"] != cfg["ha_device_id"]:
        blockers.append("printer identity")
    if args.command == "preflight":
        return {**report, "blockers": blockers, "ams_mapping": snapshot["ams_mapping"]}
    require(not blockers, "Preflight blocked: " + ", ".join(blockers))
    require(args.sha256 == report["sha256"], "File changed")
    name = args.remote or args.file.name
    require(name.endswith(".gcode.3mf") and not re.search(r"[/\\\r\n]", name), "Expected a root-level slice name")
    return dict(domain="bambu_lab", service="print_project_file", data=dict(
        device_id=cfg["ha_device_id"], filepath=name, plate=args.plate, use_ams=True,
        ams_mapping=",".join(map(str, snapshot["ams_mapping"])), timelapse=False,
        bed_leveling=True, flow_cali=True, vibration_cali=True, layer_inspect=True))


def camera(ha, prefix, out):
    data = ha.call("ha_get_camera_image", entity_id=f"camera.{prefix}_camera")
    require(isinstance(data, bytes) and data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"),
            "Expected a complete JPEG snapshot")
    if out is None:
        fd, path = tempfile.mkstemp(prefix="bambu-", suffix=".jpg", dir=os.environ.get("XDG_RUNTIME_DIR"))
    else:
        path = out.expanduser()
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return {"image": str(path), "bytes": len(data)}


def notify(ha, args):
    title = (args.title or "").strip()
    message = (args.message or "").strip()
    require(bool(message), "Notification message cannot be empty")
    services = ha.call("ha_list_services", domain="notify", detail_level="full").get("services") or {}
    if args.target:
        targets = []
        for raw in args.target:
            svc = raw[7:] if raw.startswith("notify.") else raw
            require(svc != "notify", "Do not broadcast to notify.notify; target individual services")
            require(f"notify.{svc}" in services, f"Unknown notify service: notify.{svc}")
            if svc not in targets:
                targets.append(svc)
    else:
        targets = sorted(
            name[7:] for name in services
            if name.startswith("notify.mobile_app_")
        )
    if not args.execute:
        return {
            "preview_only": True,
            "targets": [f"notify.{t}" for t in targets] + ["persistent_notification.create"],
            "title": title,
            "message": message,
        }
    delivered = []
    failed = []
    payload = {"message": message}
    if title:
        payload["title"] = title
    for svc in targets:
        try:
            ha.call("ha_call_service", domain="notify", service=svc, data=payload)
            delivered.append(f"notify.{svc}")
        except Exception as exc:
            failed.append({"target": f"notify.{svc}", "error": type(exc).__name__})
    try:
        ha.call("ha_call_service", domain="persistent_notification", service="create", data=payload)
        delivered.append("persistent_notification.create")
    except Exception as exc:
        failed.append({"target": "persistent_notification.create", "error": type(exc).__name__})
    require(bool(delivered), "All notification targets failed")
    return {"submitted": True, "delivered": delivered, "failed": failed}


QUERIES = ("status", "progress", "temperature", "ams", "drying", "errors")


def execute(args):
    cfg = config.load_config(args.config)
    prefix = cfg["ha_entity_prefix"]
    ha = HomeAssistant(cfg)
    cmd = args.command
    if cmd == "camera":
        return camera(ha, prefix, args.out)
    if cmd == "notify":
        return notify(ha, args)
    rows = ha.snapshot(prefix)
    require("sensor.print_status" in rows, "No matching printer; check ha_entity_prefix")
    if cmd in QUERIES:
        return summary(rows, cmd)
    if cmd == "doctor":
        return {"mcp": True, "entities": len(rows), "online": state(rows, "binary_sensor.online"),
                "device_matches": rows["sensor.print_status"]["device"] == cfg.get("ha_device_id"),
                "camera": "camera.camera" in rows, "storage": state(rows, "sensor.sd_card_status"),
                "certificate_pinned": bool(cfg.get("ftps_cert_sha256"))}
    require(cfg.get("ha_device_id") and rows["sensor.print_status"]["device"] == cfg["ha_device_id"],
            "Printer identity mismatch")
    if cmd in ("preflight", "print"):
        plan = print_plan(args, rows, cfg)
        if cmd == "preflight":
            return plan
    else:
        plan = service_plan(args, rows, cfg)
    if not args.execute:
        return {"preview_only": True, "service": plan}
    if cmd == "print":
        require(args.bed_clear and args.confirm_print, "Need fresh camera review and explicit user confirmation")
        digest = hashlib.sha256()
        with ftps.connect_ftps(cfg) as ftp:
            ftp.retrbinary("RETR /" + plan["data"]["filepath"], digest.update)
        require(digest.hexdigest() == args.sha256, "Remote slice mismatch")
        fresh = ha.snapshot(prefix)
        require(print_plan(args, fresh, cfg) == plan, "Print plan changed")
        require(all(fresh.get(k) == v for k, v in rows.items()
                    if "_tray_" in k or k.endswith(("_connected_nozzle", ".start_time", ".task_name"))),
                "Printer task or filament changed; reconfirm before printing")
    elif cmd == "stop":
        require(args.confirm_stop, "Explicit cancellation confirmation required")
    schemas = ha.call("ha_list_services", domain=plan["domain"], detail_level="full")["services"]
    schema = schemas.get(plan["domain"] + "." + plan["service"])
    require(schema is not None and set(plan["data"]) <= set(schema.get("fields", {})),
            "Unsupported HA service or parameters")
    if cmd != "print":
        fresh = ha.snapshot(prefix)
        require(fresh.get("sensor.print_status", {}).get("device") == cfg["ha_device_id"] and
                service_plan(args, fresh, cfg) == plan, "Device or controls changed")
        if cmd in ("pause", "resume", "stop"):
            require(state(rows, "sensor.start_time") == state(fresh, "sensor.start_time"), "Job changed")
    response = ha.call("ha_call_service", **plan)
    require(response.get("success") is True, "Unconfirmed service response; check status before retry")
    time.sleep(2)
    after = ha.snapshot(prefix)
    view = "drying" if cmd == "dry" else "status"
    return {"submitted": True, "service": plan["service"], "readback": summary(after, view)}
