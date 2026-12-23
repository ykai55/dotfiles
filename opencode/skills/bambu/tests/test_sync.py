import hashlib
import io
import json
import os
from pathlib import Path
import posixpath
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bambu
import sync


class FakeWebDAV:
    """In-memory WebDAV store simulating Nextcloud behavior."""

    def __init__(self, *_args, **_kwargs):
        self.dirs: set[str] = {"/"}
        self.files: dict[str, bytes] = {}

    @staticmethod
    def _norm(path: str) -> str:
        clean = "/" + "/".join(p for p in path.strip("/").split("/") if p)
        return clean if clean != "/" else "/"

    def probe(self, rel_path: str = "") -> dict:
        p = self._norm(rel_path)
        if p in self.dirs:
            return {"exists": True, "is_dir": True, "status": 207}
        if p in self.files:
            return {"exists": True, "is_dir": False, "status": 207}
        return {"exists": False, "is_dir": False, "status": 404}

    def ensure_dir(self, rel_path: str) -> bool:
        p = self._norm(rel_path)
        if p == "/":
            return False
        created = False
        cur = ""
        for seg in p.strip("/").split("/"):
            cur += "/" + seg
            if cur not in self.dirs:
                self.dirs.add(cur)
                created = True
        return created

    def list_dir(self, rel_path: str = "") -> list[dict]:
        base = self._norm(rel_path)
        entries = []
        seen = set()
        for d in sorted(self.dirs):
            if d == base:
                continue
            if posixpath.dirname(d) == base:
                name = posixpath.basename(d)
                if name not in seen:
                    seen.add(name)
                    entries.append({
                        "name": name,
                        "path": d,
                        "is_dir": True,
                        "size": 0,
                        "last_modified": "Thu, 24 Dec 2026 01:00:00 GMT",
                        "etag": "dir",
                    })
        for f, data in sorted(self.files.items()):
            if posixpath.dirname(f) == base:
                name = posixpath.basename(f)
                entries.append({
                    "name": name,
                    "path": f,
                    "is_dir": False,
                    "size": len(data),
                    "last_modified": "Thu, 24 Dec 2026 01:00:00 GMT",
                    "etag": hashlib.md5(data).hexdigest(),
                })
        return entries

    def get_bytes(self, rel_path: str) -> bytes | None:
        return self.files.get(self._norm(rel_path))

    def put_bytes(self, rel_path: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        p = self._norm(rel_path)
        parent = posixpath.dirname(p)
        if parent not in self.dirs:
            raise ValueError("Parent directory missing")
        self.files[p] = bytes(data)

    def put_file(self, rel_path: str, local_path: Path) -> int:
        data = local_path.read_bytes()
        self.put_bytes(rel_path, data)
        return len(data)

    def get_file(self, rel_path: str, local_path: Path, *, expected_sha256: str | None = None) -> int:
        data = self.get_bytes(rel_path)
        if data is None:
            raise ValueError("Remote file not found")
        if expected_sha256 and hashlib.sha256(data).hexdigest() != expected_sha256.lower():
            raise ValueError("Downloaded file checksum mismatch")
        local_path.parent.mkdir(parents=True, exist_ok=True)
        local_path.write_bytes(data)
        return len(data)


class SyncTests(unittest.TestCase):
    def setUp(self):
        self._env_backup = {
            k: os.environ.pop(k, None)
            for k in (
                "BAMBU_SYNC_CONFIG",
                "BAMBU_NEXTCLOUD_URL",
                "BAMBU_NEXTCLOUD_USER",
                "BAMBU_NEXTCLOUD_PASSWORD",
                "BAMBU_NEXTCLOUD_PASSWORD_FILE",
                "BAMBU_NEXTCLOUD_ROOT",
                "BAMBU_NEXTCLOUD_INSECURE",
            )
        }
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for k, v in self._env_backup.items():
            if v is not None:
                os.environ[k] = v
            else:
                os.environ.pop(k, None)

    def test_derive_webdav_url(self):
        base, dav = sync.derive_webdav_url("https://cloud.example.invalid/", "kai")
        self.assertEqual(base, "https://cloud.example.invalid")
        self.assertEqual(dav, "https://cloud.example.invalid/remote.php/dav/files/kai")

        base2, dav2 = sync.derive_webdav_url(
            "https://cloud.example.invalid/nextcloud/remote.php/dav/files/kai/", "kai"
        )
        self.assertEqual(base2, "https://cloud.example.invalid/nextcloud")
        self.assertEqual(dav2, "https://cloud.example.invalid/nextcloud/remote.php/dav/files/kai")

        with self.assertRaises(ValueError):
            sync.derive_webdav_url("https://user:pass@cloud.example.invalid", "kai")
        with self.assertRaises(ValueError):
            sync.derive_webdav_url("ftp://cloud.example.invalid", "kai")
        with self.assertRaises(ValueError):
            sync.derive_webdav_url("https://cloud.example.invalid", "bad/user")

    def test_setup_status_and_redaction(self):
        fake = FakeWebDAV()
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "secrets" / "bambu-sync.json"
            unconfigured = sync.status_sync(config_path=cfg_path, offline=True)
            self.assertFalse(unconfigured["configured"])
            self.assertIn("setup_hint", unconfigured)

            payload = json.dumps({
                "url": "https://secret-nc.example.invalid",
                "username": "kai",
                "password": "app-password-xyz",
                "root_dir": "/3D-Printing",
            })
            out_buf = io.StringIO()
            with (
                patch.object(sync, "NextcloudWebDAV", return_value=fake),
                patch.object(sys, "stdin", io.StringIO(payload)),
                patch.object(sys, "stdout", out_buf),
            ):
                rc = bambu.main(["sync", "setup", "--stdin-json", "--sync-config", str(cfg_path)])
            self.assertEqual(rc, 0)
            res = json.loads(out_buf.getvalue())
            self.assertTrue(res["configured"])
            self.assertTrue(res["verified"])
            self.assertTrue(res["root_created"])
            self.assertNotIn("secret-nc.example.invalid", out_buf.getvalue())
            self.assertNotIn("app-password-xyz", out_buf.getvalue())

            pw_path = cfg_path.parent / sync.DEFAULT_PASSWORD_PATH.name
            self.assertEqual(cfg_path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(pw_path.stat().st_mode & 0o777, 0o600)

            with patch.object(sync, "NextcloudWebDAV", return_value=fake):
                st = sync.status_sync(config_path=cfg_path)
            self.assertTrue(st["configured"])
            self.assertTrue(st["reachable"])
            self.assertTrue(st["root_exists"])
            self.assertNotIn("secret-nc.example.invalid", json.dumps(st))

    def test_collect_project_files_filters_junk_and_respects_ignore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "demo-project"
            (root / "cad").mkdir(parents=True)
            (root / ".venv" / "lib").mkdir(parents=True)
            (root / "scratch").mkdir()
            (root / "skill-test").mkdir()
            (root / "out").mkdir()

            (root / "README.md").write_text("# Demo\n", encoding="utf-8")
            (root / "AGENTS.md").write_text("# Notes\n", encoding="utf-8")
            (root / "demo.3mf").write_bytes(b"3mf-data")
            (root / "cad" / "build.py").write_text("print('ok')\n", encoding="utf-8")
            (root / "finished.jpg").write_bytes(b"\xff\xd8\xff")
            (root / "out" / "plate1.gcode.3mf").write_bytes(b"gcode")
            (root / ".venv" / "lib" / "pkg.py").write_text("ignored", encoding="utf-8")
            (root / "scratch" / "temp.3mf").write_bytes(b"ignored")
            (root / "skill-test" / "t.gcode.3mf").write_bytes(b"ignored")
            (root / "machine.json").write_text("{}", encoding="utf-8")
            (root / "bed.jpg").write_bytes(b"\xff\xd8")
            (root / "check-0104.jpg").write_bytes(b"\xff\xd8")
            (root / "ignored-note.md").write_text("skip me", encoding="utf-8")
            (root / ".bambusyncignore").write_text("# custom\nignored-note.md\n", encoding="utf-8")

            selected, excluded = sync.collect_project_files(root)
            self.assertEqual(
                sorted(selected.keys()),
                [".bambusyncignore", "AGENTS.md", "README.md", "cad/build.py", "demo.3mf", "finished.jpg"],
            )
            reasons = {item["path"]: item["reason"] for item in excluded}
            self.assertEqual(reasons[".venv/"], "excluded_dir")
            self.assertEqual(reasons["scratch/"], "excluded_dir")
            self.assertEqual(reasons["machine.json"], "excluded_pattern")
            self.assertEqual(reasons["bed.jpg"], "excluded_pattern")
            self.assertEqual(reasons["check-0104.jpg"], "excluded_pattern")
            self.assertEqual(reasons["out/plate1.gcode.3mf"], "gcode_skipped")
            self.assertEqual(reasons["ignored-note.md"], "ignore_file")

            with_gcode, _ = sync.collect_project_files(root, include_gcode=True)
            self.assertIn("out/plate1.gcode.3mf", with_gcode)

    def test_push_list_pull_incremental_and_conflicts(self):
        fake = FakeWebDAV()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_path = tmp_path / "bambu-sync.json"
            with patch.object(sync, "NextcloudWebDAV", return_value=fake):
                sync.setup_sync(
                    url="https://nc.example.invalid",
                    username="kai",
                    password="pw",
                    root_dir="/3D-Printing",
                    config_path=cfg_path,
                )

            proj = tmp_path / "xiaomi12-wand-mount"
            proj.mkdir()
            (proj / "AGENTS.md").write_text("# 魔杖支架\n", encoding="utf-8")
            (proj / "小米12魔杖支架.3mf").write_bytes(b"project-v1")
            (proj / "finished.jpg").write_bytes(b"\xff\xd8img")
            gcode_dir = tmp_path / "external_sliced"
            gcode_dir.mkdir()
            gcode_file = gcode_dir / "小米12魔杖支架_白色PLA.gcode.3mf"
            gcode_file.write_bytes(b"validated-gcode-v1")

            with patch.object(sync, "NextcloudWebDAV", return_value=fake):
                first = sync.push_project(
                    proj,
                    gcode=gcode_file,
                    title="小米12魔杖支架",
                    source_url="https://makerworld.com/models/123",
                    config_path=cfg_path,
                )
            self.assertEqual(len(first["uploaded"]), 4)
            self.assertEqual(first["skipped_unchanged"], [])
            self.assertEqual(first["gcode_attached"], "sliced/小米12魔杖支架_白色PLA.gcode.3mf")

            # Second push with no changes skips everything
            with patch.object(sync, "NextcloudWebDAV", return_value=fake):
                second = sync.push_project(proj, gcode=gcode_file, config_path=cfg_path)
            self.assertEqual(second["uploaded"], [])
            self.assertEqual(len(second["skipped_unchanged"]), 4)

            # List projects
            with patch.object(sync, "NextcloudWebDAV", return_value=fake):
                listing = sync.list_projects(config_path=cfg_path)
            self.assertEqual(listing["count"], 1)
            self.assertEqual(listing["projects"][0]["project"], "xiaomi12-wand-mount")
            self.assertEqual(listing["projects"][0]["title"], "小米12魔杖支架")

            # Pull to another computer directory
            pc2 = tmp_path / "pc2-mount"
            with patch.object(sync, "NextcloudWebDAV", return_value=fake):
                pulled = sync.pull_project("xiaomi12-wand-mount", pc2, config_path=cfg_path)
            self.assertEqual(len(pulled["downloaded"]), 4)
            self.assertEqual(pulled["conflicts"], [])
            self.assertEqual((pc2 / "小米12魔杖支架.3mf").read_bytes(), b"project-v1")
            self.assertEqual((pc2 / "sliced" / "小米12魔杖支架_白色PLA.gcode.3mf").read_bytes(), b"validated-gcode-v1")

            # Modify locally -> pull without --force reports conflict and CLI exits 1
            (pc2 / "小米12魔杖支架.3mf").write_bytes(b"local-unsynced-edit")
            out_buf = io.StringIO()
            with (
                patch.object(sync, "NextcloudWebDAV", return_value=fake),
                patch.object(sys, "stdout", out_buf),
            ):
                rc = bambu.main([
                    "sync", "pull", "xiaomi12-wand-mount",
                    "--dir", str(pc2),
                    "--sync-config", str(cfg_path),
                ])
            self.assertEqual(rc, 1)
            conflict_res = json.loads(out_buf.getvalue())
            self.assertEqual(len(conflict_res["conflicts"]), 1)
            self.assertEqual((pc2 / "小米12魔杖支架.3mf").read_bytes(), b"local-unsynced-edit")

            # Pull with --force overwrites cleanly
            with patch.object(sync, "NextcloudWebDAV", return_value=fake):
                forced = sync.pull_project("xiaomi12-wand-mount", pc2, force=True, config_path=cfg_path)
            self.assertEqual(forced["conflicts"], [])
            self.assertEqual((pc2 / "小米12魔杖支架.3mf").read_bytes(), b"project-v1")

    def test_pull_rejects_path_traversal_in_manifest(self):
        fake = FakeWebDAV()
        fake.ensure_dir("/3D-Printing/evil")
        fake.put_bytes(
            f"/3D-Printing/evil/{sync.MANIFEST_FILENAME}",
            json.dumps({"files": {"../escape.txt": {"sha256": None, "bytes": 4}}}).encode("utf-8"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "bambu-sync.json"
            with patch.object(sync, "NextcloudWebDAV", return_value=fake):
                sync.setup_sync(
                    url="https://nc.example.invalid",
                    username="kai",
                    password="pw",
                    config_path=cfg_path,
                )
                with self.assertRaisesRegex(ValueError, "Unsafe"):
                    sync.pull_project("evil", Path(tmp) / "dest", config_path=cfg_path)

    def test_append_print_log_and_readme(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "wand"
            proj.mkdir()
            gcode = proj / "wand_pla.gcode.3mf"
            gcode.write_bytes(b"fake")
            photo = proj / "finished.jpg"
            photo.write_bytes(b"\xff\xd8")

            fake_report = {
                "sha256": "a" * 64,
                "plates": [{
                    "plate": 1,
                    "seconds": "2280",
                    "filaments": [{"type": "PLA", "used_g": "18.5"}],
                }],
            }
            with patch.object(sync.project_mod, "validate", return_value=fake_report):
                res = sync.append_print_log(
                    proj,
                    status="pre-print",
                    gcode=gcode,
                    plate=1,
                    mapping="0",
                    title="魔杖支架",
                    source_url="https://makerworld.com/models/999",
                    note="加宽裙边",
                )
            self.assertTrue(res["readme_created"])
            self.assertEqual(res["sha256_prefix"], "a" * 12)
            readme = (proj / "README.md").read_text(encoding="utf-8")
            self.assertIn("魔杖支架", readme)
            self.assertIn("https://makerworld.com/models/999", readme)

            log_text = (proj / "PRINT_LOG.md").read_text(encoding="utf-8")
            self.assertIn("wand_pla.gcode.3mf", log_text)
            self.assertIn("PLA 18.5g", log_text)
            self.assertIn("38m", log_text)

            res2 = sync.append_print_log(proj, status="finished", photo=photo, note="完美贴合")
            self.assertFalse(res2["readme_created"])
            log_text2 = (proj / "PRINT_LOG.md").read_text(encoding="utf-8")
            self.assertIn("finished.jpg", log_text2)
            self.assertIn("完美贴合", log_text2)

    def test_propfind_xml_parsing_with_chinese_names(self):
        client = sync.NextcloudWebDAV("https://nc.example.invalid/remote.php/dav/files/kai", "kai", "pw")
        xml_payload = (
            b'<?xml version="1.0"?>'
            b'<d:multistatus xmlns:d="DAV:">'
            b'<d:response><d:href>/remote.php/dav/files/kai/3D-Printing/</d:href>'
            b'<d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop>'
            b'<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>'
            b'<d:response><d:href>/remote.php/dav/files/kai/3D-Printing/%E5%B0%8F%E7%B1%B312/</d:href>'
            b'<d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop>'
            b'<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>'
            b'<d:response><d:href>/remote.php/dav/files/kai/3D-Printing/%E6%94%AF%E6%9E%B6.3mf</d:href>'
            b'<d:propstat><d:prop><d:resourcetype/><d:getcontentlength>1234</d:getcontentlength></d:prop>'
            b'<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>'
            b'</d:multistatus>'
        )
        entries = client._parse_propfind(xml_payload, "/3D-Printing", include_self=False)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["name"], "小米12")
        self.assertTrue(entries[0]["is_dir"])
        self.assertEqual(entries[1]["name"], "支架.3mf")
        self.assertEqual(entries[1]["size"], 1234)


if __name__ == "__main__":
    unittest.main()
