"""Short-lived implicit TLS connections to printer storage."""
import ftplib
import hashlib
import json
from pathlib import Path
import ssl
import sys

from config import load_access_code, load_config, require_printer_ip
from project import validate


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


def connect_ftps(cfg: dict) -> ImplicitFTPTLS:
    ip = require_printer_ip(cfg)
    port = int(cfg.get("ftps_port", 990))
    code = load_access_code(cfg)

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ftp = ImplicitFTPTLS(context=ctx)
    ftp.connect(ip, port, timeout=15)
    pin = cfg.get("ftps_cert_sha256")
    if pin is not None:
        actual = hashlib.sha256(ftp.sock.getpeercert(binary_form=True)).hexdigest()
        if actual != str(pin).lower().replace(":", ""):
            ftp.close()
            raise SystemExit("FTPS certificate changed; verify printer identity before reconnecting")
    else:
        print("Warning: FTPS identity not pinned; trusted LAN only", file=sys.stderr)
    ftp.login("bblp", code)
    ftp.prot_p()
    return ftp


def cmd_ls(args):
    cfg = load_config(args.config)
    ftp = connect_ftps(cfg)
    try:
        target = args.path or "/"
        lines = _listing(ftp, target)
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
    report = validate(src, args.plate)
    if args.plate < 1 or report["sha256"] != args.sha256.lower():
        raise SystemExit("Expected an approved single-plate slice with matching SHA-256")
    if not report["plates"][0]["checks"]["has_thumbnail"]:
        raise SystemExit("Missing or invalid plate thumbnail; run package and revalidate")
    remote_name = args.remote_name or src.name
    remote_dir = args.dir.rstrip("/")
    if (not remote_name.endswith(".gcode.3mf") or "/" in remote_name
            or ".." in remote_dir.split("/") or any(c in remote_name + remote_dir for c in "\r\n\\")):
        raise SystemExit("Invalid remote path")
    remote_path = f"{remote_dir}/{remote_name}" if remote_dir else f"/{remote_name}"

    ftp = connect_ftps(cfg)
    try:
        if any(line.split(maxsplit=8)[-1] == remote_name for line in _listing(ftp, remote_dir)):
            raise SystemExit("Remote filename exists; choose a new name")
        sent = hashlib.sha256()
        with src.open("rb") as fh:
            ftp.storbinary(f"STOR {remote_path}", fh, blocksize=65536, callback=sent.update)
        size = ftp.size(remote_path)
        if size != src.stat().st_size or sent.hexdigest() != args.sha256.lower():
            raise SystemExit("Upload verification failed; do not print")
        print(json.dumps({"remote": remote_path, "verified_bytes": size, "sent_sha256": sent.hexdigest()}))
    finally:
        ftp.quit()


def _listing(ftp, directory):
    lines = []
    ftp.retrlines(f"LIST {directory or '/'}", lines.append)
    return [line for line in lines if line.strip()]
