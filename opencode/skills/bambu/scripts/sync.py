"""Nextcloud WebDAV synchronization for Bambu 3D printing projects and docs."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import fnmatch
import getpass
import hashlib
import http.client
import json
import os
from pathlib import Path
import posixpath
import re
import socket
import ssl
import sys
import tempfile
from urllib.parse import quote, unquote, urlsplit
import xml.etree.ElementTree as ET

import project as project_mod

DEFAULT_SYNC_CONFIG_PATH = Path("~/.config/opencode/secrets/bambu-sync.json")
DEFAULT_PASSWORD_PATH = Path("~/.config/opencode/secrets/bambu-nextcloud-password")
DEFAULT_ROOT_DIR = "/3D-Printing"
MANIFEST_FILENAME = "_bambu_manifest.json"
INDEX_FILENAME = "_index.json"
IGNORE_FILENAME = ".bambusyncignore"

DEFAULT_EXCLUDE_DIRS = frozenset({
    ".venv",
    "venv",
    ".git",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "node_modules",
    "scratch",
    "tmp",
    "temp",
    "skill-test",
    "verify",
    "usr",
    ".idea",
    ".vscode",
})

DEFAULT_EXCLUDE_FILES = frozenset({
    ".DS_Store",
    "Thumbs.db",
    "machine.json",
    "process.json",
    "pla.json",
    "petg.json",
    "abs.json",
    "asa.json",
    "tpu.json",
    "slice.json",
    "result.json",
    MANIFEST_FILENAME,
})

DEFAULT_EXCLUDE_GLOBS = (
    "*.tmp",
    "*.bak",
    "*.swp",
    "*~",
    "*.pyc",
    "*.pyo",
    "bed.jpg",
    "bed-small.jpg",
    "ready.jpg",
    "ready-small.jpg",
    "check-*.jpg",
    "finish-check-*.jpg",
    "camera-*.jpg",
    "preview-check*.png",
)

DEFAULT_INCLUDE_EXTS = frozenset({
    ".3mf",
    ".stl",
    ".step",
    ".stp",
    ".obj",
    ".scad",
    ".f3d",
    ".fcstd",
    ".py",
    ".md",
    ".txt",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".svg",
    ".pdf",
    ".csv",
})

_DAV_NS = "{DAV:}"
_INVALID_PATH_CHARS = set("\r\n\\\x00")


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def normalize_root_dir(root_dir: str | None) -> str:
    raw = (root_dir or DEFAULT_ROOT_DIR).strip()
    if not raw or raw == "/":
        return ""
    if any(ch in _INVALID_PATH_CHARS for ch in raw):
        raise ValueError("Invalid remote root directory")
    parts = [p for p in raw.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise ValueError("Remote root directory must not contain '.' or '..'")
    return "/" + "/".join(parts)


def normalize_project_slug(name: str) -> str:
    raw = name.strip()
    if not raw or raw in (".", "..") or "/" in raw or any(ch in _INVALID_PATH_CHARS for ch in raw):
        raise ValueError("Invalid project name")
    return raw


def normalize_rel_path(rel_path: str) -> str:
    raw = rel_path.strip().lstrip("/")
    if not raw or any(ch in _INVALID_PATH_CHARS for ch in raw):
        raise ValueError("Invalid relative path")
    parts = [p for p in raw.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise ValueError("Unsafe relative path")
    return "/".join(parts)


def derive_webdav_url(url: str, username: str) -> tuple[str, str]:
    raw_url = (url or "").strip().rstrip("/")
    user = (username or "").strip()
    if not raw_url:
        raise ValueError("Nextcloud URL is required")
    if not user or any(ch in _INVALID_PATH_CHARS for ch in user) or "/" in user:
        raise ValueError("Valid Nextcloud username is required")
    parsed = urlsplit(raw_url)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise ValueError("Nextcloud URL must start with https:// or http:// and include a host")
    if parsed.username or parsed.password:
        raise ValueError("Do not embed credentials inside the Nextcloud URL")

    lower_path = parsed.path.lower()
    marker = "/remote.php/dav/"
    if marker in lower_path:
        idx = lower_path.index(marker)
        base_path = parsed.path[:idx].rstrip("/")
        base_url = f"{parsed.scheme}://{parsed.netloc}{base_path}"
        return base_url, raw_url

    base_url = raw_url
    webdav_url = f"{base_url}/remote.php/dav/files/{quote(user, safe='')}"
    return base_url, webdav_url


def _write_secret_file(path: Path, content: str) -> None:
    target = path.expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target.parent, 0o700)
    except OSError:
        pass
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(target.parent))
    try:
        os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_name, target)
        os.chmod(target, 0o600)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def resolve_sync_config_path(config_path: str | Path | None = None) -> Path:
    raw = str(config_path) if config_path else os.environ.get("BAMBU_SYNC_CONFIG") or str(DEFAULT_SYNC_CONFIG_PATH)
    return Path(raw).expanduser()


def load_sync_config(config_path: str | Path | None = None) -> dict:
    path = resolve_sync_config_path(config_path)
    cfg: dict = {}
    if path.is_file():
        cfg = json.loads(path.read_text(encoding="utf-8"))

    if os.environ.get("BAMBU_NEXTCLOUD_URL"):
        cfg["base_url"] = os.environ["BAMBU_NEXTCLOUD_URL"].strip()
        cfg.pop("webdav_url", None)
    if os.environ.get("BAMBU_NEXTCLOUD_USER"):
        cfg["username"] = os.environ["BAMBU_NEXTCLOUD_USER"].strip()
    if os.environ.get("BAMBU_NEXTCLOUD_PASSWORD_FILE"):
        cfg["password_file"] = os.environ["BAMBU_NEXTCLOUD_PASSWORD_FILE"].strip()
    if os.environ.get("BAMBU_NEXTCLOUD_ROOT"):
        cfg["root_dir"] = os.environ["BAMBU_NEXTCLOUD_ROOT"].strip()
    if os.environ.get("BAMBU_NEXTCLOUD_INSECURE", "").lower() in ("1", "true", "yes"):
        cfg["insecure"] = True

    cfg.setdefault("provider", "nextcloud")
    cfg.setdefault("password_file", str(DEFAULT_PASSWORD_PATH))
    cfg["root_dir"] = normalize_root_dir(cfg.get("root_dir", DEFAULT_ROOT_DIR))
    cfg["_config_path"] = str(path)

    if cfg.get("base_url") and cfg.get("username") and not cfg.get("webdav_url"):
        base_url, webdav_url = derive_webdav_url(cfg["base_url"], cfg["username"])
        cfg["base_url"] = base_url
        cfg["webdav_url"] = webdav_url
    return cfg


def load_sync_password(cfg: dict) -> str:
    env_pw = os.environ.get("BAMBU_NEXTCLOUD_PASSWORD")
    if env_pw:
        return env_pw.strip()
    pw_path = Path(cfg.get("password_file", str(DEFAULT_PASSWORD_PATH))).expanduser()
    if not pw_path.is_file():
        raise ValueError("Nextcloud password file not found; run 'bambu.py sync setup'")
    pw = pw_path.read_text(encoding="utf-8").strip()
    if not pw:
        raise ValueError("Nextcloud password file is empty; run 'bambu.py sync setup'")
    return pw


def is_configured(cfg: dict) -> bool:
    has_pw = bool(
        os.environ.get("BAMBU_NEXTCLOUD_PASSWORD")
        or Path(cfg.get("password_file", str(DEFAULT_PASSWORD_PATH))).expanduser().is_file()
    )
    return bool(cfg.get("webdav_url") and cfg.get("username") and has_pw)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


class NextcloudWebDAV:
    """Minimal stdlib-only WebDAV client for Nextcloud."""

    def __init__(self, webdav_url: str, username: str, password: str, *, insecure: bool = False, timeout: int = 60):
        parsed = urlsplit(webdav_url.rstrip("/"))
        if parsed.scheme not in ("https", "http") or not parsed.netloc:
            raise ValueError("Invalid WebDAV endpoint configuration")
        self.scheme = parsed.scheme
        self.host = parsed.hostname or ""
        self.port = parsed.port or (443 if self.scheme == "https" else 80)
        self.base_path = parsed.path.rstrip("/")
        self.timeout = timeout
        self.insecure = insecure
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        self._auth_header = f"Basic {token}"

    def _connect(self, timeout: int | None = None) -> http.client.HTTPConnection:
        t = timeout or self.timeout
        if self.scheme == "https":
            ctx = ssl.create_default_context()
            if self.insecure:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            return http.client.HTTPSConnection(self.host, self.port, timeout=t, context=ctx)
        return http.client.HTTPConnection(self.host, self.port, timeout=t)

    def _encode_rel(self, rel_path: str) -> str:
        clean = rel_path.strip("/")
        if not clean:
            return self.base_path or "/"
        encoded = "/".join(quote(seg, safe="") for seg in clean.split("/") if seg)
        return f"{self.base_path}/{encoded}"

    def _request(
        self,
        method: str,
        rel_path: str,
        *,
        body: bytes | object | None = None,
        headers: dict[str, str] | None = None,
        timeout: int | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        req_headers = {"Authorization": self._auth_header, "User-Agent": "bambu-skill-sync/1.0"}
        if headers:
            req_headers.update(headers)
        target = self._encode_rel(rel_path)
        conn = self._connect(timeout=timeout)
        try:
            conn.request(method, target, body=body, headers=req_headers)
            resp = conn.getresponse()
            data = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            status = resp.status
        except ssl.SSLError:
            raise ValueError("Nextcloud TLS verification failed") from None
        except (OSError, http.client.HTTPException):
            raise ValueError("Failed to connect to Nextcloud WebDAV server") from None
        finally:
            conn.close()

        if status in (401, 403):
            raise ValueError("Nextcloud authentication failed; check username and app password")
        return status, resp_headers, data

    def probe(self, rel_path: str = "") -> dict:
        status, _, data = self._request(
            "PROPFIND",
            rel_path,
            body=(
                b'<?xml version="1.0" encoding="utf-8"?>'
                b'<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/><d:getcontentlength/></d:prop></d:propfind>'
            ),
            headers={"Depth": "0", "Content-Type": "application/xml; charset=utf-8"},
        )
        if status == 404:
            return {"exists": False, "is_dir": False, "status": status}
        if status not in (200, 207):
            raise ValueError(f"Unexpected WebDAV PROPFIND status: {status}")
        entries = self._parse_propfind(data, rel_path, include_self=True)
        is_dir = bool(entries and entries[0]["is_dir"])
        return {"exists": True, "is_dir": is_dir, "status": status}

    def list_dir(self, rel_path: str = "") -> list[dict]:
        status, _, data = self._request(
            "PROPFIND",
            rel_path,
            body=(
                b'<?xml version="1.0" encoding="utf-8"?>'
                b'<d:propfind xmlns:d="DAV:"><d:prop>'
                b'<d:resourcetype/><d:getcontentlength/><d:getlastmodified/><d:getetag/>'
                b'</d:prop></d:propfind>'
            ),
            headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
        )
        if status == 404:
            return []
        if status not in (200, 207):
            raise ValueError(f"Unexpected WebDAV list status: {status}")
        return self._parse_propfind(data, rel_path, include_self=False)

    def _parse_propfind(self, xml_bytes: bytes, base_rel: str, *, include_self: bool) -> list[dict]:
        root = ET.fromstring(xml_bytes)
        expected_self = self._encode_rel(base_rel).rstrip("/")
        decoded_base = unquote(self.base_path).rstrip("/")
        decoded_self = unquote(expected_self).rstrip("/")

        results = []
        for resp in root.findall(f"{_DAV_NS}response"):
            href_el = resp.find(f"{_DAV_NS}href")
            if href_el is None or not href_el.text:
                continue
            href_path = unquote(urlsplit(href_el.text).path).rstrip("/")
            if not include_self and href_path == decoded_self:
                continue

            prop = None
            for propstat in resp.findall(f"{_DAV_NS}propstat"):
                st = propstat.findtext(f"{_DAV_NS}status", "")
                if " 200 " in st or st.endswith(" 200"):
                    prop = propstat.find(f"{_DAV_NS}prop")
                    break
            if prop is None:
                prop = resp.find(f"{_DAV_NS}propstat/{_DAV_NS}prop")
            if prop is None:
                continue

            rtype = prop.find(f"{_DAV_NS}resourcetype")
            is_dir = rtype is not None and rtype.find(f"{_DAV_NS}collection") is not None
            length_text = prop.findtext(f"{_DAV_NS}getcontentlength")
            size = int(length_text) if length_text and length_text.isdigit() else 0
            last_modified = prop.findtext(f"{_DAV_NS}getlastmodified") or ""
            etag = (prop.findtext(f"{_DAV_NS}getetag") or "").strip('"')

            rel = href_path
            if decoded_base and rel.startswith(decoded_base):
                rel = rel[len(decoded_base):]
            rel = rel.lstrip("/")
            name = posixpath.basename(rel) if rel else ""
            results.append({
                "name": name,
                "path": "/" + rel if rel else "/",
                "is_dir": is_dir,
                "size": size,
                "last_modified": last_modified,
                "etag": etag,
            })
        return results

    def ensure_dir(self, rel_path: str) -> bool:
        clean = rel_path.strip("/")
        if not clean:
            return False
        created_any = False
        accum: list[str] = []
        for seg in clean.split("/"):
            if not seg:
                continue
            accum.append(seg)
            current = "/" + "/".join(accum)
            status, _, _ = self._request("MKCOL", current)
            if status == 201:
                created_any = True
            elif status in (301, 302, 405):
                continue
            else:
                raise ValueError(f"Failed to create remote directory (HTTP {status})")
        return created_any

    def get_bytes(self, rel_path: str) -> bytes | None:
        status, _, data = self._request("GET", rel_path)
        if status == 404:
            return None
        if status != 200:
            raise ValueError(f"Failed to read remote file (HTTP {status})")
        return data

    def put_bytes(self, rel_path: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        status, _, _ = self._request(
            "PUT",
            rel_path,
            body=data,
            headers={"Content-Type": content_type, "Content-Length": str(len(data))},
        )
        if status not in (200, 201, 204):
            raise ValueError(f"Failed to write remote file (HTTP {status})")

    def put_file(self, rel_path: str, local_path: Path) -> int:
        size = local_path.stat().st_size
        with local_path.open("rb") as fh:
            status, _, _ = self._request(
                "PUT",
                rel_path,
                body=fh,
                headers={"Content-Type": "application/octet-stream", "Content-Length": str(size)},
                timeout=max(self.timeout, 300),
            )
        if status not in (200, 201, 204):
            raise ValueError(f"Failed to upload file (HTTP {status})")
        return size

    def get_file(self, rel_path: str, local_path: Path, *, expected_sha256: str | None = None) -> int:
        target = self._encode_rel(rel_path)
        req_headers = {"Authorization": self._auth_header, "User-Agent": "bambu-skill-sync/1.0"}
        local_path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect(timeout=max(self.timeout, 300))
        fd, tmp_name = tempfile.mkstemp(prefix=f".{local_path.name}.", dir=str(local_path.parent))
        total = 0
        digest = hashlib.sha256()
        try:
            conn.request("GET", target, headers=req_headers)
            resp = conn.getresponse()
            if resp.status in (401, 403):
                raise ValueError("Nextcloud authentication failed; check username and app password")
            if resp.status != 200:
                raise ValueError(f"Failed to download remote file (HTTP {resp.status})")
            with os.fdopen(fd, "wb") as fh:
                fd = -1
                while chunk := resp.read(65536):
                    fh.write(chunk)
                    digest.update(chunk)
                    total += len(chunk)
            if expected_sha256 and digest.hexdigest() != expected_sha256.lower():
                raise ValueError("Downloaded file checksum mismatch")
            os.replace(tmp_name, local_path)
            return total
        except Exception:
            if fd != -1:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            if isinstance(sys.exc_info()[1], ssl.SSLError):
                raise ValueError("Nextcloud TLS verification failed") from None
            if isinstance(sys.exc_info()[1], (OSError, http.client.HTTPException)):
                raise ValueError("Failed to connect to Nextcloud WebDAV server") from None
            raise
        finally:
            conn.close()


def _build_client(cfg: dict) -> NextcloudWebDAV:
    if not cfg.get("webdav_url") or not cfg.get("username"):
        raise ValueError("Nextcloud sync is not configured; run 'bambu.py sync setup'")
    pw = load_sync_password(cfg)
    return NextcloudWebDAV(
        cfg["webdav_url"],
        cfg["username"],
        pw,
        insecure=bool(cfg.get("insecure", False)),
    )


def _load_ignore_patterns(local_dir: Path) -> list[str]:
    ignore_file = local_dir / IGNORE_FILENAME
    if not ignore_file.is_file():
        return []
    patterns = []
    for line in ignore_file.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            patterns.append(stripped)
    return patterns


def _matches_any(rel_posix: str, name: str, patterns: tuple[str, ...] | list[str]) -> bool:
    return any(fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(rel_posix, pat) for pat in patterns)


def collect_project_files(
    local_dir: Path,
    *,
    include_gcode: bool = False,
    max_file_bytes: int = 200 * 1024 * 1024,
) -> tuple[dict[str, Path], list[dict]]:
    root = local_dir.expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Project directory not found: {local_dir}")

    custom_ignores = _load_ignore_patterns(root)
    selected: dict[str, Path] = {}
    excluded: list[dict] = []

    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        kept_dirs = []
        for d in sorted(dirnames):
            rel_d = (rel_dir / d).as_posix() if rel_dir != Path(".") else d
            if d in DEFAULT_EXCLUDE_DIRS or _matches_any(rel_d, d, custom_ignores):
                excluded.append({"path": rel_d + "/", "reason": "excluded_dir"})
            else:
                kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            full = Path(dirpath) / fname
            if full.is_symlink() or not full.is_file():
                continue
            rel_posix = (rel_dir / fname).as_posix() if rel_dir != Path(".") else fname
            if fname in DEFAULT_EXCLUDE_FILES or _matches_any(rel_posix, fname, DEFAULT_EXCLUDE_GLOBS):
                excluded.append({"path": rel_posix, "reason": "excluded_pattern"})
                continue
            if custom_ignores and _matches_any(rel_posix, fname, custom_ignores):
                excluded.append({"path": rel_posix, "reason": "ignore_file"})
                continue
            lower_name = fname.lower()
            if lower_name.endswith(".gcode.3mf") and not include_gcode:
                excluded.append({"path": rel_posix, "reason": "gcode_skipped"})
                continue
            ext = full.suffix.lower()
            if ext not in DEFAULT_INCLUDE_EXTS and fname != IGNORE_FILENAME:
                excluded.append({"path": rel_posix, "reason": "unsupported_ext"})
                continue
            size = full.stat().st_size
            if size > max_file_bytes:
                excluded.append({"path": rel_posix, "reason": "oversized", "bytes": size})
                continue
            selected[normalize_rel_path(rel_posix)] = full

    return selected, excluded


def _remote_join(*parts: str) -> str:
    cleaned = [p.strip("/") for p in parts if p and p.strip("/")]
    return "/" + "/".join(cleaned) if cleaned else "/"


def _read_remote_json(client: NextcloudWebDAV, remote_path: str) -> dict | None:
    raw = client.get_bytes(remote_path)
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def _discover_main_3mf(selected: dict[str, Path]) -> str | None:
    candidates = [
        rel for rel in sorted(selected)
        if rel.lower().endswith(".3mf") and not rel.lower().endswith(".gcode.3mf")
    ]
    if not candidates:
        return None
    non_orig = [c for c in candidates if "original" not in Path(c).name.lower()]
    return non_orig[0] if non_orig else candidates[0]


def _list_remote_files_recursive(client: NextcloudWebDAV, base_remote_dir: str, prefix: str = "") -> list[dict]:
    current = _remote_join(base_remote_dir, prefix) if prefix else base_remote_dir
    files = []
    for item in client.list_dir(current):
        name = item["name"]
        if not name or name == MANIFEST_FILENAME:
            continue
        rel = f"{prefix}/{name}" if prefix else name
        if item["is_dir"]:
            files.extend(_list_remote_files_recursive(client, base_remote_dir, rel))
        else:
            files.append({"path": normalize_rel_path(rel), "size": item["size"], "etag": item["etag"]})
    return files


def setup_sync(
    *,
    url: str,
    username: str,
    password: str,
    root_dir: str = DEFAULT_ROOT_DIR,
    config_path: str | Path | None = None,
    password_path: str | Path | None = None,
    insecure: bool = False,
    verify: bool = True,
    create_root: bool = True,
) -> dict:
    base_url, webdav_url = derive_webdav_url(url, username)
    norm_root = normalize_root_dir(root_dir)
    if not (password or "").strip():
        raise ValueError("Nextcloud password is required")

    cfg_file = resolve_sync_config_path(config_path)
    pw_file = Path(password_path).expanduser() if password_path else (cfg_file.parent / DEFAULT_PASSWORD_PATH.name)

    verified = False
    root_created = False
    if verify:
        client = NextcloudWebDAV(webdav_url, username.strip(), password.strip(), insecure=insecure)
        probe_res = client.probe("")
        if not probe_res["exists"]:
            raise ValueError("Nextcloud WebDAV root not found; check Nextcloud URL and username")
        verified = True
        if create_root and norm_root:
            root_created = client.ensure_dir(norm_root)

    _write_secret_file(pw_file, password.strip() + "\n")
    cfg_payload = {
        "provider": "nextcloud",
        "base_url": base_url,
        "webdav_url": webdav_url,
        "username": username.strip(),
        "password_file": str(pw_file),
        "root_dir": norm_root or DEFAULT_ROOT_DIR,
        "insecure": bool(insecure),
    }
    _write_secret_file(cfg_file, json.dumps(cfg_payload, ensure_ascii=False, indent=2) + "\n")

    return {
        "configured": True,
        "provider": "nextcloud",
        "username": username.strip(),
        "root_dir": cfg_payload["root_dir"],
        "config_path": str(cfg_file),
        "password_file": str(pw_file),
        "verified": verified,
        "root_created": root_created,
    }


def status_sync(*, config_path: str | Path | None = None, offline: bool = False) -> dict:
    cfg = load_sync_config(config_path)
    configured = is_configured(cfg)
    result: dict = {
        "configured": configured,
        "provider": cfg.get("provider", "nextcloud"),
        "username": cfg.get("username"),
        "root_dir": cfg.get("root_dir", DEFAULT_ROOT_DIR),
        "config_path": cfg.get("_config_path"),
        "password_configured": bool(
            os.environ.get("BAMBU_NEXTCLOUD_PASSWORD")
            or Path(cfg.get("password_file", str(DEFAULT_PASSWORD_PATH))).expanduser().is_file()
        ),
        "reachable": None,
        "root_exists": None,
    }
    if not configured:
        result["setup_hint"] = (
            "未配置 Nextcloud 同步。可在对话中提供 Nextcloud 地址、用户名和密码（推荐使用应用密码），"
            "或在终端运行 python3 scripts/bambu.py sync setup 完成配置。"
        )
        return result
    if offline:
        return result
    client = _build_client(cfg)
    base_probe = client.probe("")
    result["reachable"] = bool(base_probe["exists"])
    if result["reachable"]:
        root_probe = client.probe(cfg["root_dir"])
        result["root_exists"] = bool(root_probe["exists"] and root_probe["is_dir"])
    return result


def list_projects(*, config_path: str | Path | None = None) -> dict:
    cfg = load_sync_config(config_path)
    client = _build_client(cfg)
    root_dir = cfg["root_dir"]
    entries = client.list_dir(root_dir)
    index_data = _read_remote_json(client, _remote_join(root_dir, INDEX_FILENAME)) or {}
    indexed = index_data.get("projects", {}) if isinstance(index_data.get("projects"), dict) else {}

    seen: dict[str, dict] = {}
    for entry in entries:
        if not entry["is_dir"] or not entry["name"] or entry["name"].startswith("_"):
            continue
        slug = entry["name"]
        meta = dict(indexed.get(slug, {}))
        meta.setdefault("project", slug)
        meta["remote_dir"] = _remote_join(root_dir, slug)
        if entry.get("last_modified") and not meta.get("updated_at"):
            meta["updated_at"] = entry["last_modified"]
        seen[slug] = meta

    projects = sorted(seen.values(), key=lambda x: str(x.get("updated_at") or ""), reverse=True)
    return {
        "root_dir": root_dir,
        "count": len(projects),
        "projects": projects,
    }


def push_project(
    local_dir: Path,
    *,
    project_slug: str | None = None,
    gcode: Path | None = None,
    include_gcode: bool = False,
    title: str | None = None,
    source_url: str | None = None,
    note: str | None = None,
    dry_run: bool = False,
    max_file_mb: int = 200,
    config_path: str | Path | None = None,
) -> dict:
    root_local = local_dir.expanduser().resolve()
    slug = normalize_project_slug(project_slug or root_local.name)
    selected, excluded = collect_project_files(
        root_local,
        include_gcode=include_gcode,
        max_file_bytes=max_file_mb * 1024 * 1024,
    )

    gcode_attached = None
    if gcode is not None:
        gcode_path = gcode.expanduser().resolve()
        if not gcode_path.is_file():
            raise ValueError(f"G-code package not found: {gcode}")
        rel_gcode = normalize_rel_path(f"sliced/{gcode_path.name}")
        selected[rel_gcode] = gcode_path
        gcode_attached = rel_gcode

    cfg = load_sync_config(config_path)
    root_dir = cfg["root_dir"]
    remote_project_dir = _remote_join(root_dir, slug)

    local_hashes: dict[str, dict] = {}
    for rel, fpath in sorted(selected.items()):
        local_hashes[rel] = {
            "sha256": sha256_file(fpath),
            "bytes": fpath.stat().st_size,
        }

    client = None if dry_run and not is_configured(cfg) else _build_client(cfg)
    remote_manifest = None
    if client is not None:
        remote_manifest = _read_remote_json(client, _remote_join(remote_project_dir, MANIFEST_FILENAME))
    remote_files = (
        remote_manifest.get("files", {})
        if isinstance(remote_manifest, dict) and isinstance(remote_manifest.get("files"), dict)
        else {}
    )

    to_upload = []
    skipped = []
    for rel, info in local_hashes.items():
        prev = remote_files.get(rel)
        if isinstance(prev, dict) and prev.get("sha256") == info["sha256"]:
            skipped.append(rel)
        else:
            to_upload.append((rel, selected[rel], info))

    uploaded_report = []
    total_uploaded = 0
    if not dry_run:
        assert client is not None
        client.ensure_dir(remote_project_dir)
        ensured_dirs = {remote_project_dir}
        for rel, fpath, info in to_upload:
            remote_file = _remote_join(remote_project_dir, rel)
            parent_dir = posixpath.dirname(remote_file)
            if parent_dir not in ensured_dirs:
                client.ensure_dir(parent_dir)
                ensured_dirs.add(parent_dir)
            written = client.put_file(remote_file, fpath)
            total_uploaded += written
            uploaded_report.append({"path": rel, "bytes": written, "sha256": info["sha256"]})

        merged_files = dict(remote_files)
        now = _now_iso()
        for rel, info in local_hashes.items():
            merged_files[rel] = {
                "sha256": info["sha256"],
                "bytes": info["bytes"],
                "updated_at": now,
            }
        new_manifest = {
            "project": slug,
            "title": title or (remote_manifest.get("title") if isinstance(remote_manifest, dict) else None) or slug,
            "source_url": source_url or (remote_manifest.get("source_url") if isinstance(remote_manifest, dict) else None),
            "note": note or (remote_manifest.get("note") if isinstance(remote_manifest, dict) else None),
            "main_3mf": _discover_main_3mf(selected) or (remote_manifest.get("main_3mf") if isinstance(remote_manifest, dict) else None),
            "updated_at": now,
            "updated_by": socket.gethostname(),
            "files": merged_files,
        }
        client.put_bytes(
            _remote_join(remote_project_dir, MANIFEST_FILENAME),
            json.dumps(new_manifest, ensure_ascii=False, indent=2).encode("utf-8"),
            content_type="application/json; charset=utf-8",
        )

        index_path = _remote_join(root_dir, INDEX_FILENAME)
        index_data = _read_remote_json(client, index_path) or {"projects": {}}
        if not isinstance(index_data.get("projects"), dict):
            index_data["projects"] = {}
        index_data["updated_at"] = now
        index_data["projects"][slug] = {
            "project": slug,
            "title": new_manifest["title"],
            "source_url": new_manifest["source_url"],
            "main_3mf": new_manifest["main_3mf"],
            "file_count": len(merged_files),
            "updated_at": now,
            "updated_by": new_manifest["updated_by"],
            "last_gcode": gcode_attached or index_data["projects"].get(slug, {}).get("last_gcode"),
        }
        client.put_bytes(
            index_path,
            json.dumps(index_data, ensure_ascii=False, indent=2).encode("utf-8"),
            content_type="application/json; charset=utf-8",
        )
    else:
        for rel, _, info in to_upload:
            uploaded_report.append({"path": rel, "bytes": info["bytes"], "sha256": info["sha256"]})
            total_uploaded += info["bytes"]

    return {
        "project": slug,
        "remote_dir": remote_project_dir,
        "dry_run": dry_run,
        "uploaded": uploaded_report,
        "skipped_unchanged": skipped,
        "excluded_count": len(excluded),
        "gcode_attached": gcode_attached,
        "total_uploaded_bytes": total_uploaded,
    }


def pull_project(
    project_slug: str,
    local_dir: Path,
    *,
    force: bool = False,
    dry_run: bool = False,
    config_path: str | Path | None = None,
) -> dict:
    slug = normalize_project_slug(project_slug)
    cfg = load_sync_config(config_path)
    client = _build_client(cfg)
    remote_project_dir = _remote_join(cfg["root_dir"], slug)

    probe_res = client.probe(remote_project_dir)
    if not probe_res["exists"] or not probe_res["is_dir"]:
        raise ValueError(f"Remote project not found: {slug}")

    remote_manifest = _read_remote_json(client, _remote_join(remote_project_dir, MANIFEST_FILENAME))
    remote_entries: dict[str, dict] = {}
    if isinstance(remote_manifest, dict) and isinstance(remote_manifest.get("files"), dict):
        for rel, meta in remote_manifest["files"].items():
            norm_rel = normalize_rel_path(rel)
            remote_entries[norm_rel] = {
                "sha256": meta.get("sha256") if isinstance(meta, dict) else None,
                "bytes": meta.get("bytes", 0) if isinstance(meta, dict) else 0,
            }
    else:
        for item in _list_remote_files_recursive(client, remote_project_dir):
            remote_entries[item["path"]] = {"sha256": None, "bytes": item["size"]}

    dest_root = local_dir.expanduser().resolve()
    downloaded = []
    skipped = []
    conflicts = []

    for rel, meta in sorted(remote_entries.items()):
        target = (dest_root / rel).resolve()
        if dest_root not in target.parents and target != dest_root:
            raise ValueError(f"Unsafe remote path rejected: {rel}")

        expected_sha = meta.get("sha256")
        if target.is_file():
            local_sha = sha256_file(target)
            if expected_sha and local_sha == expected_sha:
                skipped.append(rel)
                continue
            if not force:
                conflicts.append({"path": rel, "local_sha256": local_sha, "remote_sha256": expected_sha})
                continue

        if dry_run:
            downloaded.append({"path": rel, "bytes": meta.get("bytes", 0)})
        else:
            dest_root.mkdir(parents=True, exist_ok=True)
            written = client.get_file(
                _remote_join(remote_project_dir, rel),
                target,
                expected_sha256=expected_sha,
            )
            downloaded.append({"path": rel, "bytes": written})

    return {
        "project": slug,
        "remote_dir": remote_project_dir,
        "local_dir": str(dest_root),
        "dry_run": dry_run,
        "downloaded": downloaded,
        "skipped_unchanged": skipped,
        "conflicts": conflicts,
    }


def _format_duration(seconds: str | int | float | None) -> str:
    if seconds is None or seconds == "":
        return "-"
    try:
        secs = int(float(seconds))
    except (TypeError, ValueError):
        return "-"
    if secs <= 0:
        return "-"
    h, rem = divmod(secs, 3600)
    m = rem // 60
    return f"{h}h {m}m" if h else f"{m}m"


def append_print_log(
    local_dir: Path,
    *,
    status: str = "pre-print",
    gcode: Path | None = None,
    plate: int = 0,
    mapping: str | None = None,
    photo: Path | None = None,
    note: str | None = None,
    title: str | None = None,
    source_url: str | None = None,
) -> dict:
    root_local = local_dir.expanduser().resolve()
    root_local.mkdir(parents=True, exist_ok=True)

    readme_created = False
    readme_path = root_local / "README.md"
    if not readme_path.exists() and (title or source_url):
        lines = [f"# {title or root_local.name}", ""]
        if source_url:
            lines.append(f"- **来源链接**：{source_url}")
        lines.extend([
            f"- **创建时间**：{_now_iso()}",
            "",
            "## 工艺与排雷笔记",
            "",
            f"- {note or '待补充'}",
            "",
        ])
        readme_path.write_text("\n".join(lines), encoding="utf-8")
        readme_created = True

    file_label = "-"
    plate_label = str(plate) if plate else "-"
    filaments_label = "-"
    time_label = "-"
    sha_label = "-"

    if gcode is not None:
        gcode_path = gcode.expanduser().resolve()
        if not gcode_path.is_file():
            raise ValueError(f"G-code package not found: {gcode}")
        file_label = gcode_path.name
        report = project_mod.validate(gcode_path, plate)
        sha_label = report["sha256"][:12]
        if report.get("plates"):
            p = report["plates"][0]
            plate_label = str(p.get("plate") or plate or "-")
            time_label = _format_duration(p.get("seconds"))
            fils = []
            for f in p.get("filaments", []):
                ftype = f.get("type") or "?"
                grams = f.get("used_g") or "?"
                fils.append(f"{ftype} {grams}g")
            if fils:
                filaments_label = ", ".join(fils)

    photo_label = "-"
    if photo is not None:
        photo_path = photo.expanduser().resolve()
        try:
            photo_label = photo_path.relative_to(root_local).as_posix()
        except ValueError:
            photo_label = photo_path.name

    log_path = root_local / "PRINT_LOG.md"
    if not log_path.exists():
        header = (
            f"# {title or root_local.name} 打印记录\n\n"
            "| 时间 | 主机 | 状态 | 文件 | 盘号 | 耗材 | 耗时 | 料盘映射 | SHA-256 | 成品照 | 备注 |\n"
            "|---|---|---|---|---|---|---|---|---|---|---|\n"
        )
        log_path.write_text(header, encoding="utf-8")

    def _cell(val: str | None) -> str:
        text = (val or "-").replace("|", "/").replace("\n", " ").strip()
        return text or "-"

    row = (
        f"| {_cell(_now_iso())} | {_cell(socket.gethostname())} | {_cell(status)} | "
        f"{_cell(file_label)} | {_cell(plate_label)} | {_cell(filaments_label)} | "
        f"{_cell(time_label)} | {_cell(mapping)} | {_cell(sha_label)} | "
        f"{_cell(photo_label)} | {_cell(note)} |\n"
    )
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(row)

    return {
        "log_path": str(log_path),
        "readme_created": readme_created,
        "status": status,
        "file": file_label,
        "plate": plate_label,
        "sha256_prefix": sha_label,
    }


def run_sync_command(args) -> dict:
    action = args.sync_action
    if action == "setup":
        if args.stdin_json:
            raw = sys.stdin.read()
            if not raw.strip():
                raise ValueError("Expected JSON payload on stdin")
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError("Stdin payload must be a JSON object")
            url = str(payload.get("url") or payload.get("base_url") or payload.get("webdav_url") or "")
            username = str(payload.get("username") or payload.get("user") or "")
            password = str(payload.get("password") or "")
            root_dir = str(payload.get("root_dir") or args.root_dir or DEFAULT_ROOT_DIR)
            insecure = bool(payload.get("insecure", args.insecure))
        else:
            if not sys.stdin.isatty():
                raise ValueError("Use --stdin-json when running setup non-interactively")
            url = input("Nextcloud 地址 (如 https://cloud.example.com): ").strip()
            username = input("Nextcloud 用户名: ").strip()
            password = getpass.getpass("Nextcloud 密码 (推荐应用密码): ").strip()
            root_input = input(f"远端根目录 [{args.root_dir}]: ").strip()
            root_dir = root_input or args.root_dir
            insecure = bool(args.insecure)
        return setup_sync(
            url=url,
            username=username,
            password=password,
            root_dir=root_dir,
            config_path=args.sync_config,
            insecure=insecure,
            verify=not args.skip_verify,
            create_root=not args.no_create_root,
        )

    if action == "status":
        return status_sync(config_path=args.sync_config, offline=args.offline)
    if action == "list":
        return list_projects(config_path=args.sync_config)
    if action == "push":
        return push_project(
            args.dir,
            project_slug=args.project,
            gcode=args.gcode,
            include_gcode=args.include_gcode,
            title=args.title,
            source_url=args.source_url,
            note=args.note,
            dry_run=args.dry_run,
            max_file_mb=args.max_file_mb,
            config_path=args.sync_config,
        )
    if action == "pull":
        return pull_project(
            args.project,
            args.dir,
            force=args.force,
            dry_run=args.dry_run,
            config_path=args.sync_config,
        )
    if action == "log":
        return append_print_log(
            args.dir,
            status=args.status,
            gcode=args.gcode,
            plate=args.plate,
            mapping=args.mapping,
            photo=args.photo,
            note=args.note,
            title=args.title,
            source_url=args.source_url,
        )
    raise ValueError(f"Unknown sync action: {action}")
