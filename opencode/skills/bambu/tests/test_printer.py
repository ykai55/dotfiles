import contextlib
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bambu
import printer


class PrinterTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.cfg = {"ha_entity_prefix": "demo", "ha_device_id": "printer"}
        stack.enter_context(patch.object(printer.config, "load_config", return_value=self.cfg))
        stack.enter_context(patch.object(printer.filament, "catalog", return_value=[
            {"name": "Silk @Demo", "filament_id": "custom"}]))
        self.ha = stack.enter_context(patch.object(printer, "HomeAssistant")).return_value
        self.ftp = stack.enter_context(patch.object(printer.ftps, "connect_ftps"))
        stack.enter_context(patch.object(printer.time, "sleep"))
        self.rows = {
            "sensor.print_status": {"state": "idle", "device": "printer"},
            "binary_sensor.online": {"state": "on"},
            "binary_sensor.print_error": {"state": "off"},
            "binary_sensor.hms_errors": {"state": "off"},
            "sensor.sd_card_status": {"state": "normal"},
            "sensor.bed_temperature": {"state": "42"},
            "sensor.task_name": {"state": "demo", "attrs": {}},
            "sensor.start_time": {"state": "now"},
            "binary_sensor.ams_1_drying": {"state": "off", "device": "box"},
            "light.chamber_light": {"state": "off"},
            "button.pause": {"state": "unknown"},
            "button.stop": {"state": "unknown"},
            "button.resume": {"state": "unknown"},
            "select.printing_speed": {"state": "standard"},
            "fan.part_fan": {"state": "off", "attrs": {"percentage": 0}},
        }
        for n in range(1, 5):
            self.rows[f"sensor.ams_1_tray_{n}"] = {"state": "PLA", "attrs": {
                "type": "PLA", "filament_id": "custom", "empty": False, "color": "#123456FF",
                "remain": -1, "remaining_weight_g": None}}
        self.ha.snapshot.return_value = self.rows
        self.parse = bambu.build_parser().parse_args

    def test_read_commands_and_name_resolution(self):
        for cmd in (*printer.QUERIES, "doctor"):
            with self.subTest(cmd=cmd):
                self.assertTrue(printer.execute(self.parse([cmd])))
        tray = printer.execute(self.parse(["ams"]))["trays"]["2"]
        self.assertEqual((tray["tray"], tray["name"], tray["remain"]), (3, "Silk", None))
        self.ha.call.assert_not_called()

    def test_no_accidental_controls(self):
        for command in ("light on", "fan part 60", "speed silent", "dry start 1 --temp 45 --hours 2 --safe-max 50"):
            self.assertTrue(printer.execute(self.parse(command.split()))["preview_only"])
        self.ha.call.assert_not_called()

    def test_dry_safety(self):
        args = self.parse("dry start 1 --temp 60 --safe-max 65 --hours 2 --execute".split())
        with self.assertRaisesRegex(ValueError, "PLA"):
            printer.execute(args)
        args.temp = 50
        data = printer.service_plan(args, self.rows, self.cfg)["data"]
        self.assertEqual(data, {"temp": 50, "rotate_tray": False, "device_id": "box", "duration": 2})
        del self.rows["sensor.ams_1_tray_4"]
        with self.assertRaisesRegex(ValueError, "four"):
            printer.execute(args)
        self.ha.call.assert_not_called()

    def test_task_guard(self):
        self.rows["sensor.print_status"]["state"] = "running"
        for cmd in ("pause --task other", "pause --task demo --started old",
                    "stop --task demo", "resume --task demo"):
            with self.assertRaises(ValueError):
                printer.execute(self.parse(cmd.split() + ["--execute"]))
        self.ha.call.assert_not_called()

    def test_control_once_and_readback(self):
        self.rows["sensor.print_status"]["state"] = "running"
        self.ha.call.side_effect = [{"services": {"button.press": {}}}, {"success": True}]
        after = dict(self.rows, **{"sensor.print_status": {"state": "pause"}})
        self.ha.snapshot.side_effect = [self.rows, self.rows, after]
        result = printer.execute(self.parse("pause --task demo --started now --execute".split()))
        self.assertEqual(result["readback"]["print_status"], "pause")
        self.assertEqual(self.ha.call.call_count, 2)
        self.ha.call.assert_called_with("ha_call_service", domain="button", service="press",
                                        entity_id="button.demo_pause", data={})

    def test_camera_keeps_existing_file(self):
        self.ha.call.return_value = b"\xff\xd8data\xff\xd9"
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "camera.jpg"
            args = self.parse(["camera", "--out", str(out)])
            printer.execute(args)
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                printer.execute(args)

    def test_print_preflight_confirmation_and_remote_integrity(self):
        sha = hashlib.sha256(b"approved").hexdigest()
        report = {"sha256": sha, "plates": [{"checks": {"has_thumbnail": True}, "filaments": [{
            "id": "1", "type": "PLA", "tray_info_idx": "custom", "color": "#123456", "used_g": "20"}]}]}
        options = "demo.gcode.3mf --plate 1 --mapping=2".split()
        with patch.object(printer.project, "validate", return_value=report):
            self.assertTrue(printer.execute(self.parse(["preflight", *options]))["blockers"])
            self.assertFalse(printer.execute(self.parse(["preflight", *options, "--confirm-sufficient", "2"]))["blockers"])
            options.extend(["--remaining", "2=100"])
            self.assertFalse(printer.execute(self.parse(["preflight", *options]))["blockers"])
            args = self.parse(["print", *options, "--sha256", sha, "--execute"])
            with self.assertRaisesRegex(ValueError, "confirmation"):
                printer.execute(args)
            self.ftp.assert_not_called()
            args.bed_clear = args.confirm_print = True
            with self.assertRaisesRegex(ValueError, "mismatch"):
                printer.execute(args)
            self.ha.call.assert_not_called()
            remote = self.ftp.return_value.__enter__.return_value
            remote.retrbinary.side_effect = lambda cmd, callback: callback(b"approved")
            plan = printer.print_plan(args, self.rows, self.cfg)
            self.ha.call.side_effect = [{"services": {"bambu_lab.print_project_file": {
                "fields": dict.fromkeys(plan["data"])}}}, {"success": True}]
            self.assertTrue(printer.execute(args)["submitted"])
            self.ha.call.assert_called_with("ha_call_service", **plan)

    def test_notify_skips_broadcast_and_isolates_offline_device(self):
        services = {"services": {
            "notify.notify": {},
            "notify.mobile_app_offline": {},
            "notify.mobile_app_phone": {},
        }}
        self.ha.call.return_value = services
        preview = printer.execute(self.parse(["notify", "--title", "Done", "--message", "Ready"]))
        self.assertTrue(preview["preview_only"])
        self.assertEqual(preview["targets"], [
            "notify.mobile_app_offline", "notify.mobile_app_phone", "persistent_notification.create",
        ])

        def side_effect(tool, **kwargs):
            if tool == "ha_list_services":
                return services
            if kwargs.get("service") == "mobile_app_offline":
                raise ValueError("offline")
            return {"success": True}

        self.ha.call.side_effect = side_effect
        res = printer.execute(self.parse(["notify", "--title", "Done", "--message", "Ready", "--execute"]))
        self.assertTrue(res["submitted"])
        self.assertEqual(res["delivered"], ["notify.mobile_app_phone", "persistent_notification.create"])
        self.assertEqual(res["failed"], [{"target": "notify.mobile_app_offline", "error": "ValueError"}])

        with self.assertRaisesRegex(ValueError, "broadcast"):
            printer.execute(self.parse(["notify", "--message", "Hi", "--target", "notify.notify"]))


class TransportTests(unittest.TestCase):
    def test_stream(self):
        with patch.object(printer.HomeAssistant, "__init__", return_value=None):
            ha = printer.HomeAssistant({})
        ha.seq, ha.headers, ha.url = 0, {}, "https://example.invalid"
        with patch("urllib.request.build_opener") as opener:
            ha.client = opener.return_value
            response = ha.client.open.return_value.__enter__.return_value
            response.headers.get_content_type.return_value = "text/event-stream"
            response.headers.get.return_value = "session"
            response.__iter__.return_value = [b": keepalive\n", b'data: {"id":1,"result":{"success":true}}\n']
            self.assertTrue(ha.rpc("initialize", {})["success"])
            self.assertEqual(ha.headers["Mcp-Session-Id"], "session")
