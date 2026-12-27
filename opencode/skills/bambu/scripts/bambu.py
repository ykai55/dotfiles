"""Single entry point for the Bambu skill."""
import argparse
import json
from pathlib import Path
import sys

import config
import filament
import ftps
import preset
import preview
import printer
import project
import slicer
import sync
import thumbnail


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        allow_abbrev=False,
        description="Bambu projects, filament, slicing, storage and live printer controls",
    )
    parser.add_argument(
        "--config",
        help=f"Path to private printer JSON config (default: {config.DEFAULT_CONFIG_PATH})",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_info = sub.add_parser("info", help="Print non-secret local printer metadata")
    p_info.set_defaults(func=config.cmd_info)

    p_ls = sub.add_parser("ls", help="List files on printer storage via FTPS")
    p_ls.add_argument("path", nargs="?", default="/", help="Remote path (default: /)")
    p_ls.set_defaults(func=ftps.cmd_ls)

    p_up = sub.add_parser("upload", help="Upload a sliced .gcode.3mf via FTPS")
    p_up.add_argument("file", help="Local .gcode.3mf path")
    p_up.add_argument("--plate", type=int, required=True)
    p_up.add_argument("--sha256", required=True)
    p_up.add_argument("--dir", default="/", help="Remote directory (default: /)")
    p_up.add_argument("--remote-name", help="Override filename on printer")
    p_up.set_defaults(func=ftps.cmd_upload)

    p_slice = sub.add_parser("slice", help="Slice a 3MF/STL using local slicer CLI")
    p_slice.add_argument("input", help="Input .3mf or .stl file")
    p_slice.add_argument("--plate", type=int, default=0, help="Plate index (0 = all plates)")
    p_slice.add_argument("--output-dir", help="Output directory (default: <input_dir>/sliced)")
    p_slice.add_argument("--output-name", help="Exported .gcode.3mf filename")
    p_slice.add_argument("--arrange", action="store_true", help="Auto-arrange objects on plate")
    p_slice.add_argument("--settings", help="Semicolon-separated slicer setting JSONs")
    p_slice.add_argument("--filaments", help="Semicolon-separated filament preset JSONs")
    p_slice.add_argument("--slicer", help="Explicit slicer executable path or name")
    p_slice.add_argument("--title", help="Rewrite 3D/3dmodel.model Title metadata")
    p_slice.add_argument("--description", help="Rewrite 3D/3dmodel.model Description metadata")
    p_slice.add_argument("--scrub-origin", action="store_true", help="Remove stale template/MakerWorld origin metadata")
    p_slice.add_argument("--no-thumbnails", action="store_true", help="Skip automatic 3D plate thumbnail rendering")
    p_slice.set_defaults(func=slicer.cmd_slice)

    p_pkg = sub.add_parser("package", help="Embed 3D plate thumbnails and rewrite clean project metadata")
    p_pkg.add_argument("file", type=Path, help="Target .3mf or .gcode.3mf file (updated in place)")
    p_pkg.add_argument("--plate", type=int, action="append", dest="plates", help="Plate index to render (repeatable; default all)")
    p_pkg.add_argument("--title", help="Project title (Chinese recommended)")
    p_pkg.add_argument("--description", help="Actual project / change description")
    p_pkg.add_argument("--profile-title", help="Print profile title")
    p_pkg.add_argument("--profile-description", help="Print profile / plate layout description")
    p_pkg.add_argument("--designer", help="Optional designer name")
    p_pkg.add_argument("--scrub-origin", action="store_true", help="Remove stale template/MakerWorld origin metadata")
    p_pkg.add_argument("--no-thumbnails", action="store_true", help="Update metadata only without re-rendering thumbnails")

    for name, description in (("inspect", "Read 3MF project and plate metadata"),
                              ("validate", "Verify sliced plates and G-code")):
        cmd = sub.add_parser(name, help=description)
        cmd.add_argument("file", type=Path)
        if name == "validate":
            cmd.add_argument("--plate", type=int, default=0)

    ap = sub.add_parser("preview", help="Generate an interactive 3MF preview")
    ap.set_defaults(func=preview.generate)
    ap.add_argument("threemf", type=Path)
    ap.add_argument("--plate", type=int, default=1)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--title", default="3D 模型交互预览")
    ap.add_argument("--subtitle", default="")
    ap.add_argument("--footer-left", default="")
    ap.add_argument("--footer-right", default="256 × 256 mm X2D 热床比例")
    ap.add_argument("--color", default=None, help="Override hex color e.g. #e6b333")
    ap.add_argument("--silk", action="store_true", help="Enable silk metallic sheen shader")
    ap.add_argument("--phone-ref", action="store_true", help="Add toggleable smartphone reference silhouette")
    ap.add_argument("--target-tris", type=int, default=20000)

    p_preset = sub.add_parser("preset", help="List or flatten local Bambu Studio presets")
    p_preset_cmds = p_preset.add_subparsers(dest="action", required=True)
    p_plist = p_preset_cmds.add_parser("list", help="List instantiable Studio presets")
    p_plist.add_argument("kind", choices=preset.KINDS)
    p_plist.add_argument("--studio-dir", type=Path)
    p_plist.add_argument("--match", help="Filter by substring or filament_id")
    p_plist.add_argument("--compatible-with", help="Filter by compatible printer preset name")
    p_pflat = p_preset_cmds.add_parser("flatten", help="Export a flattened preset JSON (inherits + include)")
    p_pflat.add_argument("kind", choices=preset.KINDS)
    p_pflat.add_argument("name", help="Preset name (or filament_id for filament)")
    p_pflat.add_argument("--out", type=Path, required=True)
    p_pflat.add_argument("--studio-dir", type=Path)
    p_pflat.add_argument("--machine", help="Disambiguate filament_id by compatible machine name")

    p_retarget = sub.add_parser("retarget", help="Build a project from STL or 3MF using flattened local presets")
    p_retarget.add_argument("src", type=Path, help="Source .stl mesh or .3mf project")
    p_retarget.add_argument("--out", type=Path, required=True, help="New target .3mf output path")
    p_retarget.add_argument("--machine", required=True, help="Target machine preset name, e.g. 'Bambu Lab X2D 0.4 nozzle'")
    p_retarget.add_argument("--process", required=True, help="Target process preset name, e.g. '0.20mm Standard @BBL X2D'")
    p_retarget.add_argument("--filaments", required=True, help="Comma-separated filament preset names or filament_ids")
    p_retarget.add_argument("--colors", help="Optional comma-separated #RRGGBB colors matching --filaments")
    p_retarget.add_argument("--bed-type", help="Override curr_bed_type, e.g. 'Supertack Plate'")
    p_retarget.add_argument("--set", dest="overrides", action="append", default=[], metavar="KEY=VALUE",
                            help="Process setting override (auto-registered in different_settings_to_system)")
    p_retarget.add_argument("--studio-dir", type=Path, help="Override BambuStudio config directory")
    p_retarget.add_argument("--slicer", help="Explicit slicer executable path or name")

    presets = sub.add_parser("filament", help="Read Studio presets or prepare a draft")
    cmds = presets.add_subparsers(dest="action", required=True)
    for action in ("list", "mapping"):
        cmd = cmds.add_parser(action)
        cmd.add_argument("--root", type=Path)
        cmd.add_argument("--id")
    cmd = cmds.add_parser("draft")
    cmd.add_argument("base", type=Path)
    cmd.add_argument("--name", required=True)
    cmd.add_argument("--vendor", required=True)
    cmd.add_argument("--id", required=True)
    cmd.add_argument("--out", required=True, type=Path)

    p_sync = sub.add_parser("sync", help="Configure and sync projects/docs with Nextcloud WebDAV")
    sync_cmds = p_sync.add_subparsers(dest="sync_action", required=True)

    p_ssetup = sync_cmds.add_parser("setup", help="Save and verify Nextcloud WebDAV credentials locally (0600)")
    p_ssetup.add_argument("--sync-config", type=Path, help=f"Override sync config path (default: {sync.DEFAULT_SYNC_CONFIG_PATH})")
    p_ssetup.add_argument("--root-dir", default=sync.DEFAULT_ROOT_DIR, help=f"Remote Nextcloud root directory (default: {sync.DEFAULT_ROOT_DIR})")
    p_ssetup.add_argument("--stdin-json", action="store_true", help="Read {url, username, password, root_dir?} JSON from stdin (keeps secrets out of argv)")
    p_ssetup.add_argument("--skip-verify", action="store_true", help="Save config without testing WebDAV connection")
    p_ssetup.add_argument("--no-create-root", action="store_true", help="Do not create remote root directory during setup")
    p_ssetup.add_argument("--insecure", action="store_true", help="Disable TLS certificate verification (trusted LAN only)")

    p_sstatus = sync_cmds.add_parser("status", help="Show non-secret Nextcloud sync status and connectivity")
    p_sstatus.add_argument("--sync-config", type=Path)
    p_sstatus.add_argument("--offline", action="store_true", help="Check local configuration only without connecting")

    p_slist = sync_cmds.add_parser("list", help="List projects stored in Nextcloud")
    p_slist.add_argument("--sync-config", type=Path)

    p_spush = sync_cmds.add_parser("push", help="Incrementally upload project files and docs to Nextcloud")
    p_spush.add_argument("dir", type=Path, help="Local project directory")
    p_spush.add_argument("--project", help="Remote project folder name (default: local directory name)")
    p_spush.add_argument("--gcode", type=Path, help="Attach a validated .gcode.3mf package under sliced/")
    p_spush.add_argument("--include-gcode", action="store_true", help="Include discovered *.gcode.3mf files")
    p_spush.add_argument("--title", help="Project display title for remote index")
    p_spush.add_argument("--source-url", help="Model source URL (e.g. MakerWorld link)")
    p_spush.add_argument("--note", help="Short project summary note")
    p_spush.add_argument("--dry-run", action="store_true", help="Preview files to upload without transferring")
    p_spush.add_argument("--max-file-mb", type=int, default=200, help="Skip single files larger than N MB (default: 200)")
    p_spush.add_argument("--sync-config", type=Path)

    p_spull = sync_cmds.add_parser("pull", help="Download a remote project from Nextcloud to local directory")
    p_spull.add_argument("project", help="Remote project folder name")
    p_spull.add_argument("--dir", type=Path, required=True, help="Local destination directory")
    p_spull.add_argument("--force", action="store_true", help="Overwrite locally modified files")
    p_spull.add_argument("--dry-run", action="store_true", help="Preview files to download without writing")
    p_spull.add_argument("--sync-config", type=Path)

    p_slog = sync_cmds.add_parser("log", help="Append a print record to PRINT_LOG.md (and starter README.md if missing)")
    p_slog.add_argument("dir", type=Path, help="Local project directory")
    p_slog.add_argument("--status", default="pre-print", choices=("pre-print", "finished", "failed", "note"))
    p_slog.add_argument("--gcode", type=Path, help="Validated .gcode.3mf to extract plate/filament/time/SHA-256")
    p_slog.add_argument("--plate", type=int, default=0, help="Plate index (default: 0 = infer from gcode)")
    p_slog.add_argument("--mapping", help="AMS slot mapping string, e.g. 2,-1,0")
    p_slog.add_argument("--photo", type=Path, help="Optional finished photo path")
    p_slog.add_argument("--note", help="Notes, print outcome, or fitment feedback")
    p_slog.add_argument("--title", help="Project title (used when creating starter README.md)")
    p_slog.add_argument("--source-url", help="Model source URL (used when creating starter README.md)")

    for name in (*printer.QUERIES, "doctor"):
        sub.add_parser(name, help=f"Read printer {name} via Home Assistant")
    sub.add_parser("camera", help="Save a fresh JPEG snapshot").add_argument("--out", type=Path)
    p_notify = sub.add_parser("notify", allow_abbrev=False, help="Preview or send HA notification (skips offline devices)")
    p_notify.add_argument("--title", default="")
    p_notify.add_argument("--message", required=True)
    p_notify.add_argument("--target", action="append", default=[], help="Optional notify.<service> target (repeatable)")
    p_notify.add_argument("--execute", action="store_true", help="Send notification; otherwise preview only")
    for name in ("pause", "resume", "stop", "light", "fan", "speed", "dry", "preflight", "print"):
        help_text = "Check live status or --snapshot JSON" if name == "preflight" else f"Preview {name}, or send with --execute"
        cmd = sub.add_parser(name, allow_abbrev=False, help=help_text)
        if name != "preflight":
            cmd.add_argument("--execute", action="store_true", help="Send once; otherwise preview only")
        if name in ("pause", "resume", "stop"):
            cmd.add_argument("--task", required=True)
            cmd.add_argument("--started", help="Expected start_time from progress")
            if name == "stop":
                cmd.add_argument("--confirm-stop", action="store_true")
        elif name == "light":
            cmd.add_argument("mode", choices=("on", "off"))
        elif name == "fan":
            cmd.add_argument("fan", choices=("part", "exhaust", "left_aux", "right_aux"))
            cmd.add_argument("percent", type=int, choices=range(101), metavar="0..100")
        elif name == "speed":
            cmd.add_argument("profile", choices=("silent", "standard", "sport", "ludicrous"))
        elif name == "dry":
            cmd.add_argument("action", choices=("start", "stop"))
            cmd.add_argument("ams", type=int)
            cmd.add_argument("--temp", type=int, choices=range(45, 66))
            cmd.add_argument("--safe-max", type=int)
            cmd.add_argument("--hours", type=int, choices=range(1, 25))
        else:
            cmd.add_argument("file", type=Path)
            cmd.add_argument("--plate", type=int, choices=range(1, 101), required=True, metavar="N")
            if name == "preflight":
                source = cmd.add_mutually_exclusive_group(required=True)
                source.add_argument("--snapshot", help="Offline JSON including ams_mapping; '-' reads stdin")
                source.add_argument("--mapping", help="Live 0-based AMS indices, e.g. --mapping=2,-1,0")
            else:
                cmd.add_argument("--mapping", required=True)
            cmd.add_argument("--remaining", action="append", default=[], metavar="SLOT=GRAMS")
            cmd.add_argument("--confirm-sufficient", action="append", default=[], metavar="SLOT",
                             help="User confirmed non-RFID slot(s) have sufficient filament (repeatable or comma-separated)")
            cmd.add_argument("--ignore-hms", action="store_true",
                             help="User confirmed non-blocking active HMS warning(s) may be ignored")
            if name == "print":
                cmd.add_argument("--sha256", required=True)
                cmd.add_argument("--remote")
                cmd.add_argument("--bed-clear", action="store_true")
                cmd.add_argument("--confirm-print", action="store_true")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if hasattr(args, "func"):
            args.func(args)
            return 0
        if args.command == "preset":
            if args.action == "list":
                result = preset.list_presets(args.kind, args.studio_dir, args.match, args.compatible_with)
            else:
                result = preset.export_flattened(args.kind, args.name, args.out, args.studio_dir, args.machine)
        elif args.command == "retarget":
            fils = [x.strip() for x in args.filaments.split(",") if x.strip()]
            cols = [x.strip() for x in args.colors.split(",") if x.strip()] if args.colors else None
            result = preset.retarget(
                args.src, args.out, args.machine, args.process, fils,
                colors=cols, bed_type=args.bed_type, overrides=args.overrides,
                studio_dir=args.studio_dir, slicer_exe=args.slicer, config_path=args.config,
            )
        elif args.command == "filament":
            if args.action == "draft":
                result = filament.draft(args.base, args.name, args.id, args.vendor, args.out)
            else:
                result = filament.catalog(args.root, args.id)
                if args.action == "mapping":
                    result = filament.mapping(result)
        elif args.command == "inspect":
            result = project.inspect(args.file)
        elif args.command == "package":
            result = thumbnail.package_3mf(
                args.file,
                plates=args.plates,
                embed_thumbnails=not args.no_thumbnails,
                title=args.title,
                description=args.description,
                profile_title=args.profile_title,
                profile_description=args.profile_description,
                designer=args.designer,
                scrub_origin=args.scrub_origin,
            )
        elif args.command == "validate":
            result = project.validate(args.file, args.plate)
        elif args.command == "sync":
            result = sync.run_sync_command(args)
        elif args.command == "preflight" and args.snapshot is not None:
            if args.remaining or args.confirm_sufficient or args.ignore_hms:
                parser.error("--remaining, --confirm-sufficient, and --ignore-hms are only available with live --mapping")
            result = project.validate(args.file, args.plate)
            snapshot = json.load(sys.stdin) if args.snapshot == "-" else json.loads(
                Path(args.snapshot).read_text(encoding="utf-8"))
            result["blockers"] = project.preflight(result, snapshot)
            result["source"] = "offline"
        else:
            result = printer.execute(args)
        print(json.dumps(result, ensure_ascii=False))
        if args.command == "preflight" and result["blockers"]:
            return 1
        if args.command == "sync" and args.sync_action == "pull" and result.get("conflicts"):
            return 1
        return 0
    except Exception as exc:
        # Transport exceptions may include the secret endpoint.
        message = str(exc) if type(exc) is ValueError and "://" not in str(exc) else type(exc).__name__
        print(json.dumps({"error": message, "check_state_before_retry": bool(getattr(args, "execute", False))}),
              file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    sys.exit(main())
