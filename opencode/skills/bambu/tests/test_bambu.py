import contextlib
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import bambu as cli
import ftps
import preset
import slicer
import filament
import preview
import project
import thumbnail

VALID_PNG = thumbnail.encode_png_rgba(64, 64, b"\xff" * 8192 + b"\x00" * 8192)
VALID_GCODE = b"G28\nM140 S40\nM109 S220\nM620 S0A\nM73 L1\nG1 X2 E1\n"


class BambuTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.src = self.folder / "sample.gcode.3mf"
        self.cfg = self.folder / "config.json"
        self.cfg.write_text('{"name":"test","ip":"printer.invalid","access_code":"do-not-print"}')
        self.args = ["--config", str(self.cfg)]
        self.output = io.StringIO()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(contextlib.redirect_stdout(self.output))
        stack.enter_context(contextlib.redirect_stderr(self.output))
        stack.enter_context(patch.dict("os.environ", {}, clear=True))
        self.ftp = stack.enter_context(patch.object(ftps, "connect_ftps")).return_value
        self.write_slice()

    def write_slice(self, warning="", outside="false", code=VALID_GCODE, checksum=None,
                    extra_fil_attrs="", project_cfg=None, png=VALID_PNG):
        with ZipFile(self.src, "w") as z:
            if png is not None:
                z.writestr("Metadata/plate_3.png", png)
            z.writestr("Metadata/slice_info.config", f"""<config><plate>
                <metadata key="index" value="3"/><metadata key="outside" value="{outside}"/>
                <filament id="2" used_g="7" type="PLA" color="#123456" tray_info_idx="demo"{extra_fil_attrs}/>
                {warning}</plate></config>""")
            z.writestr("Metadata/plate_3.gcode", code)
            z.writestr("Metadata/plate_3.gcode.md5", checksum or hashlib.md5(code).hexdigest())
            if project_cfg is not None:
                z.writestr("Metadata/project_settings.config", json.dumps(project_cfg))

    def test_info(self):
        cli.main(self.args + ["info"])
        info = json.loads(self.output.getvalue())
        self.assertEqual(info["ip"], "printer.invalid")
        self.assertNotIn("do-not-print", self.output.getvalue())

    def test_plate_identity(self):
        self.assertEqual(project.validate(self.src, 3)["plates"][0]["plate"], 3)
        with self.assertRaises(ValueError):
            project.validate(self.src, 1)
        with ZipFile(self.src, "a") as z:
            z.writestr("Metadata/plate_4.gcode", "extra")
        with self.assertRaises(ValueError):
            project.validate(self.src)

    def test_invalid_slices(self):
        for kw in (
            {"warning": "<warning/>"},
            {"outside": "true"},
            {"checksum": "bad"},
            {"code": b"; no extrusion"},
            {"code": b""},
            {"code": b"M140 S40\nM109 S220\nG1 X2 E1\n"},  # missing G28
            {"code": b"G28\nM140 S40\n; M109 S220\nG1 X2 E1\n"},  # commented nozzle heat
            {"code": b"G28\nM109 S220\nG1 X2 E1\n"},  # missing bed heat
            # Exact v1 air-print regression: stub start gcode + total_load_time=0 + no M620
            {"code": b"G28\nG1 Z5\nM140 S40\nM109 S220\nG1 X2 E1\n",
             "extra_fil_attrs": ' total_load_time="0.00"'},
            {"code": b"G28\nM140 S40\nM109 S220\nG1 X2 E1\n",
             "project_cfg": {"printer_model": "Bambu Lab X2D", "machine_start_gcode": "G28\nG1 Z5"}},
            {"code": b"G28\nM140 S40\nM109 S220\nG1 X2 E1\n",
             "project_cfg": {"printer_model": "Bambu Lab X2D", "machine_start_gcode": "G28\nM109 S220"}},
        ):
            with self.subTest(**kw), self.assertRaises(ValueError):
                self.write_slice(**kw)
                project.validate(self.src)

    def test_preflight_rfid_remain_fallback(self):
        report = project.validate(self.src, 3)
        tray = dict(type="PLA", color="#123456FF", empty=False, filament_id="demo",
                    remaining_weight_g=None, remain_enabled=True, remain=100)
        state = dict(print_status="idle", print_error="off", hms_errors="off", sd_card_status="normal",
                     ams_mapping=[-1, 2], trays={"2": tray})
        self.assertEqual(project.preflight(report, state), [])
        # Too low percentage (<5%) or insufficient conservative weight blocks
        self.assertTrue(project.preflight(report, state | {"trays": {"2": dict(tray, remain=4)}}))
        self.assertTrue(project.preflight(report, state | {"trays": {"2": dict(tray, remain=None)}}))
        self.assertTrue(project.preflight(report, state | {"trays": {"2": dict(tray, remain_enabled=False)}}))
        # Non-RFID slot passes when user explicitly confirms sufficient filament
        self.assertEqual(project.preflight(report, state | {"trays": {"2": dict(tray, remain=None, user_confirmed_sufficient=True)}}), [])
        # Known-low RFID slot still blocks even if user_confirmed_sufficient is set
        self.assertTrue(project.preflight(report, state | {"trays": {"2": dict(tray, remain=4, user_confirmed_sufficient=True)}}))

    def test_slice_benign_x2d_diagnostics_allowed(self):
        dest = self.folder / "x2d_ok.gcode.3mf"
        args = self.args + ["slice", str(self.src), "--plate", "3", "--output-dir", str(self.folder),
                            "--output-name", dest.name]

        def run(cmd, stdout, stderr):
            (Path(cmd[cmd.index("--outputdir") + 1]) / dest.name).write_bytes(self.src.read_bytes())
            stdout.write(b"[2026-12-19 00:00:00] [error]   [GCodeProcessor.cpp:5973 process_T] Invalid T command (T65279).\n")
            stdout.write(b"[2026-12-19 00:00:00] [error]   [GCodeProcessor.cpp:5973 process_T] Invalid T command (T65535).\n")
            stdout.write(b"[error] [BambuStudio.cpp:681 glfw_callback] OSMesa: Library not found\n")
            stdout.write(b"[error] [BambuStudio.cpp:6695 operator()] Failed to create GLFW window\n")
            return subprocess.CompletedProcess(cmd, 0)

        with patch.object(slicer, "resolve_slicer", return_value="slicer"), \
             patch.object(subprocess, "run", side_effect=run), patch.object(thumbnail, "package_3mf") as package:
            self.assertEqual(cli.main(args), 0)
        package.assert_called_once()
        payload = json.loads(self.output.getvalue().splitlines()[-1])
        self.assertEqual(payload["log_issues"], 0)
        self.assertEqual(len(payload["ignored_diagnostics"]), 4)
        self.assertEqual(len(self.output.getvalue().splitlines()), 1)
        self.assertTrue(dest.is_file())

    def test_invalid_preview_blocks_upload(self):
        for png in (None, b"bad", VALID_PNG[:-8], thumbnail.encode_png_rgba(64, 64, bytes(16384)),
                    thumbnail.encode_png_rgba(64, 64, b"\xff" * 16384),
                    thumbnail.encode_png_rgba(32, 32, bytes(2048) + b"\xff" * 2048)):
            with self.subTest(length=len(png or b"")):
                self.write_slice(png=png)
                report = project.validate(self.src, 3)
                self.assertFalse(report["plates"][0]["checks"]["has_thumbnail"])
                with self.assertRaisesRegex(SystemExit, "thumbnail"):
                    cli.main(self.args + ["upload", str(self.src), "--plate", "3", "--sha256", report["sha256"]])
        self.ftp.storbinary.assert_not_called()

    def test_slice_fails_if_packaging_fails_or_omits_preview(self):
        self.write_slice(png=None)
        dest = self.folder / "preview.gcode.3mf"
        args = self.args + ["slice", str(self.src), "--plate", "3", "--output-dir", str(self.folder),
                            "--output-name", dest.name]

        def run(cmd, stdout, stderr):
            (Path(cmd[cmd.index("--outputdir") + 1]) / dest.name).write_bytes(self.src.read_bytes())
            return subprocess.CompletedProcess(cmd, 0)

        with patch.object(slicer, "resolve_slicer", return_value="slicer"), \
             patch.object(subprocess, "run", side_effect=run), patch.object(thumbnail, "package_3mf") as package:
            package.side_effect = [ValueError("no mesh"), None]
            for message in ("no mesh", "invalid thumbnail"):
                with self.assertRaises(SystemExit):
                    cli.main(args)
                self.assertIn(message, self.output.getvalue().splitlines()[-1])
                self.assertFalse(dest.exists())

    def test_preflight(self):
        report = project.validate(self.src, 3)
        tray = dict(type="PLA", color="#123456FF", empty=False, filament_id="demo", remaining_weight_g=10)
        state = dict(print_status="idle", print_error="off", hms_errors="off", sd_card_status="normal",
                     ams_mapping=[-1, 2], trays={"2": tray})
        self.assertEqual(project.preflight(report, state), [])
        for bad in ({"print_status": "running"}, {"print_status": "failed"},
                    {"print_status": "failed", "current_stage": "printing"},
                    {"hms_errors": "unknown"}, {"print_error": "on"},
                    {"sd_card_status": "missing"}, {"ams_mapping": [2]}, {"ams_mapping": [0, 2]},
                    {"trays": {}}, {"trays": {"2": dict(tray, remaining_weight_g=None)}},
                    {"trays": {"2": dict(tray, type="PETG")}}):
            with self.subTest(**bad):
                self.assertTrue(project.preflight(report, state | bad))
        # After a cleared previous failed/cancelled job (current_stage == idle, no errors), new print is allowed
        self.assertEqual(project.preflight(report, state | {"print_status": "failed", "current_stage": "idle"}), [])
        # Active non-blocking HMS warning passes only when explicitly approved via ignore_hms
        self.assertTrue(project.preflight(report, state | {"hms_errors": "on"}))
        self.assertEqual(project.preflight(report, state | {"hms_errors": "on", "ignore_hms": True}), [])
        self.assertTrue(project.preflight(report, state | {"hms_errors": "unknown", "ignore_hms": True}))
        self.write_slice(png=None)
        self.assertIn("thumbnail", project.preflight(project.validate(self.src, 3), state)[0])

    def test_upload(self):
        sha = project.validate(self.src)["sha256"]
        args = self.args + ["upload", str(self.src), "--plate", "3", "--sha256"]
        with self.assertRaises(SystemExit):
            cli.main(args + ["bad"])
        self.ftp.storbinary.assert_not_called()
        self.ftp.storbinary.side_effect = lambda cmd, f, blocksize, callback: callback(f.read())
        self.ftp.size.return_value = 1
        with self.assertRaisesRegex(SystemExit, "verification"):
            cli.main(args + [sha])
        self.ftp.quit.assert_called_once()
        self.ftp.size.return_value = self.src.stat().st_size
        cli.main(args + [sha])
        self.assertIn("verified_bytes", self.output.getvalue())
        self.ftp.retrlines.side_effect = lambda cmd, cb: cb("file " + self.src.name)
        with self.assertRaisesRegex(SystemExit, "exists"):
            cli.main(args + [sha])

    def test_slice_stale_and_diagnostics(self):
        dest = self.folder / "result.gcode.3mf"
        args = self.args + ["slice", str(self.src), "--plate", "3", "--output-dir", str(self.folder),
                            "--output-name", dest.name, "--no-thumbnails"]

        def run(cmd, stdout, stderr):
            (Path(cmd[cmd.index("--outputdir") + 1]) / dest.name).write_bytes(self.src.read_bytes())
            stdout.write(b"[error] example\n")
            return subprocess.CompletedProcess(cmd, 0)

        with patch.object(slicer, "resolve_slicer", return_value="slicer"), patch.object(subprocess, "run", side_effect=run):
            with self.assertRaisesRegex(SystemExit, "diagnostics"):
                cli.main(args)
            self.assertFalse(dest.exists())
            dest.write_bytes(b"existing")
            with self.assertRaisesRegex(SystemExit, "new"):
                cli.main(args)
            self.assertEqual(dest.read_bytes(), b"existing")

    def test_failed_slice_leaves_no_output(self):
        dest = self.folder / "failed.gcode.3mf"
        with patch.object(slicer, "resolve_slicer", return_value="slicer"), patch.object(
            subprocess, "run", return_value=subprocess.CompletedProcess(["slicer"], -11)
        ), self.assertRaises(SystemExit):
            cli.main(self.args + ["slice", str(self.src), "--output-dir", str(self.folder),
                                  "--output-name", dest.name])
        self.assertFalse(dest.exists())

    def test_filament_draft(self):
        base = self.folder / "base.json"
        original = dict(name="Test", filament_id="P0000001", inherits="", filament_type=["PLA"],
                        compatible_printers=["Demo"], setting_id="old")
        original["from"] = "User"
        base.write_text(json.dumps(original))
        out = self.folder / "demo.json"
        args = (base, "New @Demo", "P0000002", "Vendor", out)
        filament.draft(*args)
        self.assertEqual(filament.mapping(filament.catalog(self.folder, "P0000002")), {"P0000002": "New"})
        self.assertNotIn("setting_id", json.loads(out.read_text()))
        self.assertEqual(json.loads(base.read_text()), original)
        with self.assertRaises(FileExistsError):
            filament.draft(*args)
        with self.assertRaises(ValueError):
            filament.mapping([original, dict(original, name="Conflict")])

    def test_preview_and_inspect(self):
        with ZipFile(self.src, "a") as z:
            z.writestr("Metadata/project_settings.config", '{"filament_colour":["#111111","#222222"]}')
            z.writestr("Metadata/model_settings.config", """<config><object id="1">
              <part id="2"><metadata key="extruder" value="2"/></part></object>
              <plate><metadata key="plater_id" value="1"/><model_instance>
              <metadata key="object_id" value="1"/></model_instance></plate></config>""")
            z.writestr("3D/3dmodel.model", f"""<model xmlns="{preview.NS['m']}"><resources>
              <object id="1"><components><component objectid="2"/></components></object>
              <object id="2"><mesh><vertices><vertex x="0" y="0" z="0"/><vertex x="1" y="0" z="0"/>
              <vertex x="0" y="1" z="0"/></vertices><triangles><triangle v1="0" v2="1" v3="2"/>
              </triangles></mesh></object></resources><build><item objectid="1"/></build></model>""")
        self.assertEqual(project.inspect(self.src)["plates"][0]["instances"][0]["declared_slots"], [1, 2])
        self.assertEqual(preview.load_plate_mesh(self.src, 1)[1][0][-1], 2)
        with self.assertRaises(ValueError):
            preview.load_plate_mesh(self.src, 2)
        out = self.folder / "preview.html"
        cli.main(["preview", str(self.src), "--out", str(out), "--title", "<demo>"])
        self.assertIn("&lt;demo&gt;", out.read_text())
        self.assertLess(out.stat().st_size, 512 * 1024)
        big = self.folder / "big.html"
        with self.assertRaises(SystemExit):
            cli.main(["preview", str(self.src), "--out", str(big), "--title", "x" * 512000])
        self.assertFalse(big.exists())

    def test_offline_preflight_never_connects(self):
        args = ["preflight", str(self.src), "--plate", "3", "--snapshot", "-"]
        with patch.object(cli.printer, "HomeAssistant") as ha, patch.object(sys, "stdin", io.StringIO("{}")):
            self.assertEqual(cli.main(args), 1)
            self.assertEqual(json.loads(self.output.getvalue())["source"], "offline")
            ha.assert_not_called()
        with self.assertRaises(SystemExit):
            cli.main(args + ["--mapping=2"])

    def test_filament_entry_point(self):
        (self.folder / "sample.json").write_text('{"filament_id":"demo","name":"Test @Demo"}')
        self.assertEqual(cli.main(["filament", "mapping", "--root", str(self.folder)]), 0)
        self.assertEqual(json.loads(self.output.getvalue()), {"demo": "Test"})

    def test_macos_studio_dir_discovery(self):
        fake_home = self.folder / "mac_home"
        fil_dir = fake_home / "Library/Application Support/BambuStudio/user/12345/filament/base"
        fil_dir.mkdir(parents=True)
        (fil_dir / "demo.json").write_text('{"filament_id":"P0000099","name":"Mac Silk @X2D"}')
        with patch.dict("os.environ", {"HOME": str(fake_home)}, clear=True), \
             patch.object(filament.sys, "platform", "darwin"), \
             patch.object(preset.sys, "platform", "darwin"):
            self.assertEqual(
                preset.default_studio_dir(),
                fake_home / "Library/Application Support/BambuStudio",
            )
            self.assertEqual(filament.mapping(filament.catalog(None)), {"P0000099": "Mac Silk"})

    def _make_studio_tree(self):
        studio = self.folder / "studio"
        (studio / "system/BBL/machine").mkdir(parents=True)
        (studio / "system/BBL/process").mkdir(parents=True)
        (studio / "system/BBL/filament").mkdir(parents=True)
        (studio / "user/u1/filament/base").mkdir(parents=True)

        (studio / "system/BBL/machine/base_m.json").write_text(json.dumps({
            "type": "machine", "name": "base_m", "instantiation": "false",
            "printer_model": "Bambu Lab X2D", "nozzle_diameter": ["0.4", "0.4"],
        }))
        (studio / "system/BBL/machine/tpl_start.json").write_text(json.dumps({
            "name": "tpl_start", "instantiation": "false",
            "machine_start_gcode": "G28\nM140 S40\nM109 S220\nM620 S0A\n",
        }))
        (studio / "system/BBL/machine/X2D 0.4.json").write_text(json.dumps({
            "type": "machine", "name": "Bambu Lab X2D 0.4 nozzle", "instantiation": "true",
            "inherits": "base_m", "include": ["tpl_start"],
            "change_filament_gcode": "M620 S[next_extruder]A\n",
        }))
        (studio / "system/BBL/process/base_p.json").write_text(json.dumps({
            "type": "process", "name": "base_p", "instantiation": "false",
            "wall_loops": "2", "outer_wall_speed": ["200", "200", "200", "200", "200", "200"],
        }))
        (studio / "system/BBL/process/std.json").write_text(json.dumps({
            "type": "process", "name": "0.20mm Standard @BBL X2D", "instantiation": "true",
            "inherits": "base_p", "layer_height": "0.2",
        }))
        # User custom filament intentionally omits "type": "filament" (matches real Bambu Studio user presets)
        (studio / "user/u1/filament/base/custom_silk.json").write_text(json.dumps({
            "from": "User", "inherits": "", "name": "Demo Silk @X2D",
            "filament_id": "P0000097", "filament_type": ["PLA"],
            "compatible_printers": ["Bambu Lab X2D 0.4 nozzle"],
            "nozzle_temperature": ["220"] * 6,
        }))
        return studio

    def test_preset_flatten_and_list(self):
        studio = self._make_studio_tree()
        machines = preset.list_presets("machine", studio)
        self.assertEqual([m["name"] for m in machines], ["Bambu Lab X2D 0.4 nozzle"])

        out_m = self.folder / "flat_m.json"
        self.assertEqual(cli.main([
            "preset", "flatten", "machine", "Bambu Lab X2D 0.4 nozzle",
            "--studio-dir", str(studio), "--out", str(out_m),
        ]), 0)
        flat_m = json.loads(out_m.read_text())
        self.assertIn("M620 S0A", flat_m["machine_start_gcode"])
        self.assertNotIn("inherits", flat_m)
        self.assertNotIn("include", flat_m)

        out_f = self.folder / "flat_f.json"
        preset.export_flattened("filament", "P0000097", out_f, studio, machine="Bambu Lab X2D 0.4 nozzle")
        flat_f = json.loads(out_f.read_text())
        self.assertEqual(flat_f["type"], "filament")
        self.assertEqual(flat_f["filament_id"], "P0000097")

    def test_retarget_stl_loads_presets_in_one_pass(self):
        studio = self._make_studio_tree()
        src = self.folder / "part.STL"
        src.write_bytes(b"solid fixture\nendsolid fixture\n")
        dst = self.folder / "new.3mf"

        def export(cmd, **kwargs):
            self.assertEqual(Path(cmd[-1]), src)
            machine, process = [json.loads(Path(p).read_text()) for p in cmd[cmd.index("--load-settings") + 1].split(";")]
            filament = json.loads(Path(cmd[cmd.index("--load-filaments") + 1]).read_text())
            self.assertEqual(filament["filament_colour"], ["#FFFFFF"])
            out = Path(cmd[cmd.index("--outputdir") + 1]) / cmd[cmd.index("--export-3mf") + 1]
            with ZipFile(out, "w") as z:
                z.writestr("Metadata/project_settings.config", json.dumps({**machine, **process}))
            return subprocess.CompletedProcess(cmd, 0)

        with patch.object(slicer, "resolve_slicer", return_value="slicer"), \
             patch.object(subprocess, "run", side_effect=export) as run:
            opts = (src, dst, "Bambu Lab X2D 0.4 nozzle", "0.20mm Standard @BBL X2D", ["P0000097"])
            preset.retarget(*opts, studio_dir=studio, colors=["#FFFFFF"], overrides=["wall_loops=4"])
            run.assert_called_once()
            with ZipFile(dst) as z:
                self.assertEqual(json.loads(z.read("Metadata/project_settings.config"))["wall_loops"], "4")
            dst.unlink()
            src.write_bytes(self.src.read_bytes())
            with self.assertRaisesRegex(ValueError, "ZIP"):
                preset.retarget(*opts, studio_dir=studio)
            run.assert_called_once()

    def test_retarget_scrubs_foreign_gcode_aligns_nozzles_and_trims_slots(self):
        studio = self._make_studio_tree()
        src_proj = self.folder / "foreign.3mf"
        with ZipFile(src_proj, "w") as z:
            z.writestr("Metadata/project_settings.config", json.dumps({
                "printer_model": "Bambu Lab A1",
                "machine_start_gcode": "MALICIOUS_GCODE",
                "filament_settings_id": ["Old1", "Old2"],
                "filament_colour": ["#111111", "#222222"],
            }))
            z.writestr("Metadata/model_settings.config",
                       '<config><object id="1"><metadata key="extruder" value="1"/></object></config>')

        captured_sanitized = {}

        def fake_slicer(cmd, stdout, stderr, text):
            in_3mf = Path(cmd[-1])
            with ZipFile(in_3mf) as zin:
                captured_sanitized["ps"] = json.loads(zin.read("Metadata/project_settings.config"))
            out_dir = Path(cmd[cmd.index("--outputdir") + 1])
            out_name = cmd[cmd.index("--export-3mf") + 1]
            # Simulate Bambu Studio exporting 2 slots (1 replaced + 1 stale) and single-nozzle arrays
            mp = Path(cmd[cmd.index("--load-settings") + 1].split(";")[0])
            pp = Path(cmd[cmd.index("--load-settings") + 1].split(";")[1])
            mdata = json.loads(mp.read_text())
            pdata = json.loads(pp.read_text())
            exported_ps = {
                **mdata, **pdata,
                "printer_settings_id": mdata["name"],
                "print_settings_id": pdata["name"],
                "filament_settings_id": ["Demo Silk @X2D", "Old2"],
                "filament_ids": ["P0000097", "OLD"],
                "filament_colour": ["#F98C36", "#222222"],
                "filament_self_index": ["1"] * 6 + ["2"],
                "flush_volumes_matrix": ["0", "100", "100", "0", "0", "100", "100", "0"],
                "different_settings_to_system": ["", "", "", ""],
                "extruder_nozzle_count": ["1"],
                "extruder_nozzle_diameter": ["0.4"],
            }
            with ZipFile(out_dir / out_name, "w") as zout:
                zout.writestr("Metadata/project_settings.config", json.dumps(exported_ps))
            return subprocess.CompletedProcess(cmd, 0, stdout="")

        dst = self.folder / "target_x2d.3mf"
        with patch.object(slicer, "resolve_slicer", return_value="slicer"), \
             patch.object(preset.subprocess, "run", side_effect=fake_slicer):
            res = preset.retarget(
                src_proj, dst, "Bambu Lab X2D 0.4 nozzle", "0.20mm Standard @BBL X2D",
                ["P0000097"], colors=["#F98C36"], bed_type="Supertack Plate",
                overrides=["wall_loops=3", "outer_wall_speed=60"], studio_dir=studio,
            )
        # Foreign gcode was scrubbed before passing to slicer
        self.assertEqual(captured_sanitized["ps"]["machine_start_gcode"], "")
        self.assertTrue(dst.is_file())
        with ZipFile(dst) as z:
            ps = json.loads(z.read("Metadata/project_settings.config"))
        # Stale slot 2 trimmed; dual-nozzle arrays aligned; overrides registered & broadcast
        self.assertEqual(ps["filament_settings_id"], ["Demo Silk @X2D"])
        self.assertEqual(ps["filament_self_index"], ["1"] * 6)
        self.assertEqual(ps["flush_volumes_matrix"], ["0", "0"])
        self.assertEqual(ps["extruder_nozzle_count"], ["1", "1"])
        self.assertEqual(ps["extruder_nozzle_diameter"], ["0.4", "0.4"])
        self.assertEqual(ps["outer_wall_speed"], ["60"] * 6)
        self.assertEqual(ps["different_settings_to_system"][0], "outer_wall_speed;wall_loops")
        self.assertEqual(res["curr_bed_type"], "Supertack Plate")

        # Refuses retarget when source references a higher extruder slot than supplied filaments
        src_multi = self.folder / "multi.3mf"
        with ZipFile(src_multi, "w") as z:
            z.writestr("Metadata/model_settings.config",
                       '<config><object id="1"><metadata key="extruder" value="3"/></object></config>')
        with self.assertRaisesRegex(ValueError, "slot 3"):
            preset.retarget(
                src_multi, self.folder / "out2.3mf",
                "Bambu Lab X2D 0.4 nozzle", "0.20mm Standard @BBL X2D",
                ["P0000097"], studio_dir=studio,
            )


class ConnectionTests(unittest.TestCase):
    def test_pin_failure_before_login(self):
        with patch.object(ftps, "load_access_code", return_value="demo"), patch.object(ftps, "ImplicitFTPTLS") as ctor:
            ftp = ctor.return_value
            ftp.sock.getpeercert.return_value = b"wrong certificate"
            with self.assertRaisesRegex(SystemExit, "certificate"):
                ftps.connect_ftps({"ip": "printer.invalid", "ftps_cert_sha256": "0" * 64})
            ftp.login.assert_not_called()
            ftp.close.assert_called_once()


class ThumbnailAndMetadataTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_package_embeds_pngs_and_scrubs_stale_origin_metadata(self):
        import thumbnail

        path = self.folder / "demo.3mf"
        model_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
            '<metadata name="Title">旧模板标题</metadata>'
            '<metadata name="Designer">原作者A</metadata>'
            '<metadata name="DesignModelId">CN123456</metadata>'
            '<resources><object id="1" type="model"><mesh>'
            '<vertices>'
            '<vertex x="0" y="0" z="0"/><vertex x="40" y="0" z="0"/>'
            '<vertex x="40" y="60" z="0"/><vertex x="0" y="60" z="0"/>'
            '<vertex x="0" y="0" z="4"/><vertex x="40" y="0" z="4"/>'
            '<vertex x="40" y="60" z="4"/><vertex x="0" y="60" z="4"/>'
            '</vertices>'
            '<triangles>'
            '<triangle v1="0" v2="1" v3="2"/><triangle v1="0" v2="2" v3="3"/>'
            '<triangle v1="4" v2="5" v3="6"/><triangle v1="4" v2="6" v3="7"/>'
            '</triangles>'
            '</mesh></object></resources>'
            '<build><item objectid="1" transform="1 0 0 0 1 0 0 0 1 108 98 0"/></build>'
            '</model>'
        )
        ms_xml = (
            '<config>'
            '<object id="1"><metadata key="name" value="box"/><metadata key="extruder" value="1"/></object>'
            '<plate><metadata key="plater_id" value="1"/><metadata key="plater_name" value="测试盘"/>'
            '<model_instance><metadata key="object_id" value="1"/><metadata key="instance_id" value="0"/></model_instance>'
            '</plate></config>'
        )
        rels_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel-1" '
            'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
            '</Relationships>'
        )
        ct_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '</Types>'
        )
        with ZipFile(path, "w") as z:
            z.writestr("3D/3dmodel.model", model_xml)
            z.writestr("Metadata/model_settings.config", ms_xml)
            z.writestr("Metadata/project_settings.config", json.dumps({"filament_colour": ["#FFFFFF"]}))
            z.writestr("_rels/.rels", rels_xml)
            z.writestr("[Content_Types].xml", ct_xml)

        before = project.inspect(path)
        self.assertIn("Designer", before["stale_origin_keys"])
        self.assertFalse(before["plates"][0]["has_thumbnail"])

        res = thumbnail.package_3mf(
            path,
            plates=[1],
            embed_thumbnails=True,
            title="工牌卡套定版",
            description="45度倒角免支撑版",
            scrub_origin=True,
            size=64,
        )
        self.assertEqual(res["rendered_plates"], [1])

        after = project.inspect(path)
        self.assertEqual(after["stale_origin_keys"], [])
        self.assertEqual(after["metadata"]["Title"], "工牌卡套定版")
        self.assertEqual(after["metadata"]["Description"], "45度倒角免支撑版")
        self.assertTrue(after["plates"][0]["has_thumbnail"])
        with ZipFile(path) as z:
            png = z.read("Metadata/plate_1.png")
            small = z.read("Metadata/plate_1_small.png")
            self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertTrue(small.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertIn("/Metadata/plate_1.png", z.read("_rels/.rels").decode())
            self.assertIn('Extension="png"', z.read("[Content_Types].xml").decode())
            model_text = z.read("3D/3dmodel.model").decode()
            self.assertIn("<model ", model_text)
            self.assertNotIn("<ns0:model", model_text)
