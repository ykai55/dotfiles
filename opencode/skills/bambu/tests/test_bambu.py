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
import bambu_lan as cli
import filament
import gen_3d_preview as preview
import project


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
        self.ftp = stack.enter_context(patch.object(cli, "connect_ftps")).return_value
        self.write_slice()

    def write_slice(self, warning="", outside="false", code=b"G1 X2 E1\n", checksum=None):
        with ZipFile(self.src, "w") as z:
            z.writestr("Metadata/slice_info.config", f"""<config><plate>
                <metadata key="index" value="3"/><metadata key="outside" value="{outside}"/>
                <filament id="2" used_g="7" type="PLA" color="#123456" tray_info_idx="demo"/>
                {warning}</plate></config>""")
            z.writestr("Metadata/plate_3.gcode", code)
            z.writestr("Metadata/plate_3.gcode.md5", checksum or hashlib.md5(code).hexdigest())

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
        for kw in ({"warning": "<warning/>"}, {"outside": "true"}, {"checksum": "bad"},
                   {"code": b"; no extrusion"}, {"code": b""}):
            with self.subTest(**kw), self.assertRaises(ValueError):
                self.write_slice(**kw)
                project.validate(self.src)

    def test_preflight(self):
        report = project.validate(self.src, 3)
        tray = dict(type="PLA", color="#123456FF", empty=False, filament_id="demo", remaining_weight_g=10)
        state = dict(print_status="idle", print_error="off", hms_errors="off", sd_card_status="normal",
                     ams_mapping=[-1, 2], trays={"2": tray})
        self.assertEqual(project.preflight(report, state), [])
        for bad in ({"print_status": "running"}, {"hms_errors": "unknown"}, {"print_error": "on"},
                    {"sd_card_status": "missing"}, {"ams_mapping": [2]}, {"ams_mapping": [0, 2]},
                    {"trays": {}}, {"trays": {"2": dict(tray, remaining_weight_g=None)}},
                    {"trays": {"2": dict(tray, type="PETG")}}):
            with self.subTest(**bad):
                self.assertTrue(project.preflight(report, state | bad))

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
                            "--output-name", dest.name]

        def run(cmd, stdout, stderr):
            (Path(cmd[cmd.index("--outputdir") + 1]) / dest.name).write_bytes(self.src.read_bytes())
            stdout.write(b"[error] example\n")
            return subprocess.CompletedProcess(cmd, 0)

        with patch.object(cli, "resolve_slicer", return_value="slicer"), patch.object(subprocess, "run", side_effect=run):
            with self.assertRaisesRegex(SystemExit, "diagnostics"):
                cli.main(args)
            with self.assertRaisesRegex(SystemExit, "new"):
                cli.main(args)

    def test_failed_slice_leaves_no_output(self):
        dest = self.folder / "failed.gcode.3mf"
        with patch.object(cli, "resolve_slicer", return_value="slicer"), patch.object(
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
        with patch.object(sys, "argv", ["preview", str(self.src), "--out", str(out), "--title", "<demo>"]):
            preview.main()
        self.assertIn("&lt;demo&gt;", out.read_text())
        self.assertLess(out.stat().st_size, 512 * 1024)
        big = self.folder / "big.html"
        with patch.object(sys, "argv", ["preview", str(self.src), "--out", str(big),
                                        "--title", "x" * 512000]), self.assertRaises(SystemExit):
            preview.main()
        self.assertFalse(big.exists())


class ConnectionTests(unittest.TestCase):
    def test_pin_failure_before_login(self):
        with patch.object(cli, "load_access_code", return_value="demo"), patch.object(cli, "ImplicitFTPTLS") as ctor:
            ftp = ctor.return_value
            ftp.sock.getpeercert.return_value = b"wrong certificate"
            with self.assertRaisesRegex(SystemExit, "certificate"):
                cli.connect_ftps({"ip": "printer.invalid", "ftps_cert_sha256": "0" * 64})
            ftp.login.assert_not_called()
            ftp.close.assert_called_once()
