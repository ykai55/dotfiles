#!/usr/bin/env python3
"""Sanitized local CLI for Bambu Lab LAN-mode slicing and Implicit FTPS transfer.

All printer-specific settings (IP, serial, HA entity prefix, access code path) are
loaded from a private local config file outside Git (default:
~/.config/opencode/secrets/bambu-printer.json) or environment variables.

Monitoring, live camera snapshots, pause/resume/stop, and starting prints are handled
through the Home Assistant MCP server (`home_assistant`), so this tool only opens
short-lived FTPS connections for file transfer and wraps the local slicer CLI.
"""

import argparse
import ftplib
import json
import os
import shutil
import ssl
import subprocess
import sys
from pathlib import Path

DEFAULT_CONFIG_PATH = Path("~/.config/opencode/secrets/bambu-printer.json")
DEFAULT_ACCESS_CODE_PATH = Path("~/.config/opencode/secrets/bambu-access-code")

MACOS_SLICER_CANDIDATES = (
    "/Applications/BambuStudio.app/Contents/MacOS/BambuStudio",
    "/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer",
)


class ImplicitFTPTLS(ftplib.FTP_TLS):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._sock = None

    @property
    def sock(self):
        return self._sock

    @sock.setter
    def sock(self, value):
        if value is not None and not isinstance(value, ssl.SSLSocket):
            value = self.context.wrap_socket(value)
        self._sock = value

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(
                conn, server_hostname=self.host, session=self.sock.session
            )
        return conn, size


def load_config(config_path: str | None = None) -> dict:
    raw_path = config_path or os.environ.get("BAMBU_PRINTER_CONFIG") or str(DEFAULT_CONFIG_PATH)
    path = Path(raw_path).expanduser()
    cfg: dict = {}
    if path.is_file():
        cfg = json.loads(path.read_text(encoding="utf-8"))

    if os.environ.get("BAMBU_PRINTER_IP"):
        cfg["ip"] = os.environ["BAMBU_PRINTER_IP"]
    if os.environ.get("BAMBU_FTPS_PORT"):
        cfg["ftps_port"] = int(os.environ["BAMBU_FTPS_PORT"])
    if os.environ.get("BAMBU_ACCESS_CODE_FILE"):
        cfg["access_code_file"] = os.environ["BAMBU_ACCESS_CODE_FILE"]
    if os.environ.get("BAMBU_SLICER"):
        cfg["slicer"] = os.environ["BAMBU_SLICER"]

    cfg.setdefault("ftps_port", 990)
    cfg.setdefault("access_code_file", str(DEFAULT_ACCESS_CODE_PATH))
    return cfg


def load_access_code(cfg: dict) -> str:
    env_code = os.environ.get("BAMBU_ACCESS_CODE")
    if env_code:
        return env_code.strip()
    code_path = Path(cfg["access_code_file"]).expanduser()
    if not code_path.is_file():
        raise SystemExit(
            f"Access code file not found: {code_path} "
            "(set access_code_file in config or BAMBU_ACCESS_CODE_FILE)"
        )
    code = code_path.read_text(encoding="utf-8").strip()
    if not code:
        raise SystemExit(f"Access code file is empty: {code_path}")
    return code


def require_printer_ip(cfg: dict) -> str:
    ip = str(cfg.get("ip", "")).strip()
    if not ip:
        raise SystemExit(
            f"Printer IP not configured. Create {DEFAULT_CONFIG_PATH} "
            "or set BAMBU_PRINTER_IP."
        )
    return ip


def resolve_slicer(explicit: str | None = None, cfg: dict | None = None) -> str:
    if explicit:
        found = shutil.which(explicit) or (explicit if Path(explicit).is_file() else None)
        if found:
            return found
        raise SystemExit(f"Specified slicer not found: {explicit}")

    cfg_slicer = (cfg or {}).get("slicer")
    if cfg_slicer:
        found = shutil.which(cfg_slicer) or (cfg_slicer if Path(cfg_slicer).is_file() else None)
        if found:
            return found

    for name in ("bambu-studio", "orca-slicer"):
        found = shutil.which(name)
        if found:
            return found

    for mac_path in MACOS_SLICER_CANDIDATES:
        if Path(mac_path).is_file():
            return mac_path

    raise SystemExit("No slicer found (install bambu-studio or orca-slicer, or pass --slicer)")


def connect_ftps(cfg: dict) -> ImplicitFTPTLS:
    ip = require_printer_ip(cfg)
    port = int(cfg.get("ftps_port", 990))
    code = load_access_code(cfg)

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ftp = ImplicitFTPTLS(context=ctx)
    ftp.connect(ip, port, timeout=15)
    ftp.login("bblp", code)
    ftp.prot_p()
    return ftp


def cmd_info(args):
    cfg = load_config(args.config)
    safe = {
        k: cfg[k]
        for k in ("name", "ip", "ftps_port", "ha_device_id", "ha_entity_prefix")
        if k in cfg
    }
    safe["access_code_configured"] = bool(
        os.environ.get("BAMBU_ACCESS_CODE")
        or Path(cfg["access_code_file"]).expanduser().is_file()
    )
    print(json.dumps(safe, ensure_ascii=False, indent=2))


def cmd_ls(args):
    cfg = load_config(args.config)
    ftp = connect_ftps(cfg)
    try:
        lines: list[str] = []
        target = args.path or "/"
        ftp.retrlines(f"LIST {target}", lines.append)
        if not lines:
            print(f"(empty: {target})")
        else:
            for line in lines:
                print(line)
    finally:
        ftp.quit()


def cmd_upload(args):
    cfg = load_config(args.config)
    src = Path(args.file).expanduser().resolve()
    if not src.is_file():
        raise SystemExit(f"File not found: {src}")
    remote_name = args.remote_name or src.name
    remote_dir = args.dir.rstrip("/")
    remote_path = f"{remote_dir}/{remote_name}" if remote_dir else f"/{remote_name}"

    ftp = connect_ftps(cfg)
    try:
        with src.open("rb") as fh:
            ftp.storbinary(f"STOR {remote_path}", fh, blocksize=65536)
        print(f"Uploaded {src.name} -> {remote_path}")
    finally:
        ftp.quit()


def build_slice_command(
    slicer: str,
    src: Path,
    out_dir: Path,
    out_name: str,
    plate: int = 0,
    arrange: bool = False,
    settings: str | None = None,
    filaments: str | None = None,
) -> list[str]:
    cmd = [
        slicer,
        "--slice",
        str(plate),
        "--outputdir",
        str(out_dir),
        "--export-3mf",
        out_name,
    ]
    if arrange:
        cmd += ["--arrange", "1"]
    if settings:
        cmd += ["--load-settings", settings]
    if filaments:
        cmd += ["--load-filaments", filaments]
    cmd.append(str(src))
    return cmd


def cmd_slice(args):
    cfg = load_config(args.config)
    slicer = resolve_slicer(args.slicer, cfg)
    src = Path(args.input).expanduser().resolve()
    if not src.is_file():
        raise SystemExit(f"Input file not found: {src}")

    out_dir = (
        Path(args.output_dir).expanduser().resolve()
        if args.output_dir
        else src.parent / "sliced"
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    out_name = args.output_name or (src.stem + ".gcode.3mf")

    cmd = build_slice_command(
        slicer=slicer,
        src=src,
        out_dir=out_dir,
        out_name=out_name,
        plate=args.plate,
        arrange=args.arrange,
        settings=args.settings,
        filaments=args.filaments,
    )
    print("Running:", " ".join(cmd))
    res = subprocess.run(cmd)
    if res.returncode != 0:
        raise SystemExit(res.returncode)
    print(f"Sliced 3MF ready: {out_dir / out_name}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bambu-lan",
        description="Bambu Lab LAN-mode local slice and FTPS helper",
    )
    parser.add_argument(
        "--config",
        help=f"Path to private printer JSON config (default: {DEFAULT_CONFIG_PATH})",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_info = sub.add_parser("info", help="Print non-secret local printer metadata")
    p_info.set_defaults(func=cmd_info)

    p_ls = sub.add_parser("ls", help="List files on printer storage via FTPS")
    p_ls.add_argument("path", nargs="?", default="/", help="Remote path (default: /)")
    p_ls.set_defaults(func=cmd_ls)

    p_up = sub.add_parser("upload", help="Upload a sliced .gcode.3mf via FTPS")
    p_up.add_argument("file", help="Local .gcode.3mf path")
    p_up.add_argument("--dir", default="/", help="Remote directory (default: /)")
    p_up.add_argument("--remote-name", help="Override filename on printer")
    p_up.set_defaults(func=cmd_upload)

    p_slice = sub.add_parser("slice", help="Slice a 3MF/STL using local slicer CLI")
    p_slice.add_argument("input", help="Input .3mf or .stl file")
    p_slice.add_argument("--plate", type=int, default=0, help="Plate index (0 = all plates)")
    p_slice.add_argument("--output-dir", help="Output directory (default: <input_dir>/sliced)")
    p_slice.add_argument("--output-name", help="Exported .gcode.3mf filename")
    p_slice.add_argument("--arrange", action="store_true", help="Auto-arrange objects on plate")
    p_slice.add_argument("--settings", help="Semicolon-separated slicer setting JSONs")
    p_slice.add_argument("--filaments", help="Semicolon-separated filament preset JSONs")
    p_slice.add_argument("--slicer", help="Explicit slicer executable path or name")
    p_slice.set_defaults(func=cmd_slice)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
