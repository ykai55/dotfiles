"""Private printer configuration and environment overrides."""
import json
import os
from pathlib import Path

DEFAULT_CONFIG_PATH = Path("~/.config/opencode/secrets/bambu-printer.json")
DEFAULT_ACCESS_CODE_PATH = Path("~/.config/opencode/secrets/bambu-access-code")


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
