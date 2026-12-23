"""Local slicer discovery, execution and output validation."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from config import load_config
from project import validate
import thumbnail

MACOS_SLICER_CANDIDATES = (
    "/Applications/BambuStudio.app/Contents/MacOS/BambuStudio",
    "/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer",
)

# Known benign diagnostics emitted by Bambu Studio CLI on valid factory profiles
# (e.g., X2D dual-nozzle park/unload codes T65279 / T65535 in official start/end macros).
KNOWN_BENIGN_DIAGNOSTICS = (
    re.compile(r"\[GCodeProcessor\.cpp:\d+\s+process_T\]\s+Invalid T command \(T(?:65279|65535)\)\."),
    re.compile(r"\[BambuStudio\.cpp:\d+\s+glfw_callback\].*OSMesa: Library not found"),
    re.compile(r"\[BambuStudio\.cpp:\d+\s+operator\(\)\]\s+Failed to create GLFW window"),
)


def classify_diagnostic_line(line: str) -> str | None:
    lower = line.lower()
    if not any(tag in lower for tag in ("[error]", "[warning]", "[fatal]")):
        return None
    if any(pat.search(line) for pat in KNOWN_BENIGN_DIAGNOSTICS):
        return "benign"
    return "issue"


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

    dest = out_dir / out_name
    if (args.plate < 0 or Path(out_name).name != out_name or not out_name.endswith(".gcode.3mf")
            or dest.exists()):
        raise SystemExit("Use a new .gcode.3mf filename and nonnegative plate")
    with tempfile.TemporaryDirectory(dir=out_dir) as tmp:
        cmd = build_slice_command(slicer, src, Path(tmp), out_name, args.plate,
                                  args.arrange, args.settings, args.filaments)
        with tempfile.TemporaryFile() as log:
            proc = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT)
            log.seek(0)
            issues = 0
            ignored = []
            for raw_line in log:
                text = raw_line.decode(errors="replace").rstrip()
                kind = classify_diagnostic_line(text)
                if kind == "issue":
                    issues += 1
                elif kind == "benign":
                    ignored.append(text)
                    continue
                print(text, file=sys.stderr)
            proc.check_returncode()
        output = Path(tmp) / out_name
        want_thumbs = not getattr(args, "no_thumbnails", False)
        title = getattr(args, "title", None)
        description = getattr(args, "description", None)
        scrub_origin = bool(getattr(args, "scrub_origin", False))
        if want_thumbs or any(v is not None for v in (title, description)) or scrub_origin:
            try:
                thumbnail.package_3mf(
                    output,
                    plates=[args.plate] if args.plate > 0 else None,
                    embed_thumbnails=want_thumbs,
                    title=title,
                    description=description,
                    scrub_origin=scrub_origin,
                )
            except ValueError as exc:
                raise ValueError(f"Offline 3MF packaging failed: {exc}") from exc
        result = validate(output, args.plate)
        if want_thumbs:
            for plate in result["plates"]:
                if not plate["checks"]["has_thumbnail"]:
                    raise ValueError(f"Plate {plate['plate']}: missing or invalid thumbnail after packaging")
        if not issues:
            os.link(output, dest)
    payload = {"output": None if issues else str(dest), "log_issues": issues, **result}
    if ignored:
        payload["ignored_diagnostics"] = ignored
    print(json.dumps(payload, ensure_ascii=False))
    if issues:
        raise SystemExit("Slice produced diagnostics; review the log before use")
