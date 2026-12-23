"""Render plate thumbnails offline, check PNG content and update 3MF metadata."""
from datetime import date
import math
from pathlib import Path
import struct
import tempfile
import xml.etree.ElementTree as ET
import zipfile
import zlib

import preview

MODEL_NS = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"

STALE_ORIGIN_KEYS = (
    "DesignModelId",
    "DesignProfileId",
    "DesignRegion",
    "Designer",
    "DesignerCover",
    "DesignerUserId",
    "ProfileUserId",
    "ProfileUserName",
    "ProfileCover",
    "CopyRight",
    "Copyright",
    "License",
    "Origin",
)


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag)
    crc = zlib.crc32(data, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def has_thumbnail(archive: zipfile.ZipFile, plate: int | str) -> bool:
    """Check the main plate PNG, including visible variation and bounded dimensions."""
    name = f"Metadata/plate_{plate}.png"
    if name not in archive.namelist() or archive.getinfo(name).file_size > 8 * 1024**2:
        return False
    data = archive.read(name)
    if len(data) < 57 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return False
    width, height = struct.unpack_from(">II", data, 16)
    if width != height or not 64 <= width <= 2048:
        return False
    try:
        from PIL import Image
    except ImportError:
        # Without Pillow, accept the exact filter-0 RGBA format emitted below.
        if data[12:16] != b"IHDR" or data[37:41] != b"IDAT":
            return False
        stride = width * 4 + 1
        decoder = zlib.decompressobj()
        try:
            raw = decoder.decompress(data[41:-16], stride * height + 1)
        except zlib.error:
            return False
        if not decoder.eof or len(raw) != stride * height:
            return False
        rgba = b"".join(raw[i+1:i+stride] for i in range(0, len(raw), stride))
        if encode_png_rgba(width, height, rgba) != data:
            return False
        alpha = rgba[3::4]
        return max(alpha) > 0 and (min(alpha) != max(alpha) or rgba != rgba[:4] * (width * height))

    from io import BytesIO
    try:
        with Image.open(BytesIO(data), formats=["PNG"]) as image:
            image.verify()
        with Image.open(BytesIO(data), formats=["PNG"]) as image:
            pixels = image.convert("RGBa")
            return any(lo != hi for lo, hi in pixels.getextrema())
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return False


def encode_png_rgba(width: int, height: int, rgba: bytearray | bytes) -> bytes:
    stride = width * 4
    raw = bytearray((stride + 1) * height)
    for y in range(height):
        dst = y * (stride + 1)
        src = y * stride
        raw[dst] = 0  # Filter type 0 (None)
        raw[dst + 1:dst + 1 + stride] = rgba[src:src + stride]
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def downsample_rgba(rgba: bytearray, w: int, h: int, factor: int) -> bytearray:
    nw, nh = w // factor, h // factor
    out = bytearray(nw * nh * 4)
    f2 = factor * factor
    for y in range(nh):
        sy0 = y * factor
        for x in range(nw):
            sx0 = x * factor
            r = g = b = a = 0
            for dy in range(factor):
                row = (sy0 + dy) * w
                for dx in range(factor):
                    idx = (row + sx0 + dx) * 4
                    r += rgba[idx]
                    g += rgba[idx + 1]
                    b += rgba[idx + 2]
                    a += rgba[idx + 3]
            oi = (y * nw + x) * 4
            out[oi] = r // f2
            out[oi + 1] = g // f2
            out[oi + 2] = b // f2
            out[oi + 3] = a // f2
    return out


def _draw_line(buf: bytearray, zbuf: list[float], w: int, h: int,
               x0: float, y0: float, z0: float, x1: float, y1: float, z1: float,
               r: int, g: int, b: int, a: int = 255):
    steps = max(1, int(max(abs(x1 - x0), abs(y1 - y0))))
    inv = 1.0 / steps
    for i in range(steps + 1):
        t = i * inv
        px = int(x0 + (x1 - x0) * t)
        py = int(y0 + (y1 - y0) * t)
        if 0 <= px < w and 0 <= py < h:
            pz = z0 + (z1 - z0) * t
            zi = py * w + px
            if pz > zbuf[zi]:
                zbuf[zi] = pz
                ci = zi * 4
                buf[ci] = r
                buf[ci + 1] = g
                buf[ci + 2] = b
                buf[ci + 3] = a


def _rasterize_tri(buf: bytearray, zbuf: list[float], w: int, h: int,
                   x0: float, y0: float, z0: float,
                   x1: float, y1: float, z1: float,
                   x2: float, y2: float, z2: float,
                   r: int, g: int, b: int, a: int = 255):
    min_x = max(0, int(math.floor(min(x0, x1, x2))))
    max_x = min(w - 1, int(math.ceil(max(x0, x1, x2))))
    min_y = max(0, int(math.floor(min(y0, y1, y2))))
    max_y = min(h - 1, int(math.ceil(max(y0, y1, y2))))
    if min_x > max_x or min_y > max_y:
        return

    denom = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
    if abs(denom) < 1e-6:
        return
    inv_d = 1.0 / denom
    dy12 = y1 - y2
    dx21 = x2 - x1
    dy20 = y2 - y0
    dx02 = x0 - x2

    for py in range(min_y, max_y + 1):
        cy = py + 0.5
        row = py * w
        w0_y = dx21 * (cy - y2)
        w1_y = dx02 * (cy - y2)
        for px in range(min_x, max_x + 1):
            cx = px + 0.5
            w0 = (dy12 * (cx - x2) + w0_y) * inv_d
            if w0 < -1e-5:
                continue
            w1 = (dy20 * (cx - x2) + w1_y) * inv_d
            if w1 < -1e-5:
                continue
            w2 = 1.0 - w0 - w1
            if w2 < -1e-5:
                continue
            pz = w0 * z0 + w1 * z1 + w2 * z2
            zi = row + px
            if pz > zbuf[zi]:
                zbuf[zi] = pz
                ci = zi * 4
                buf[ci] = r
                buf[ci + 1] = g
                buf[ci + 2] = b
                buf[ci + 3] = a


def _project_view(pts: list[tuple[float, float, float]], mode: str, size: int,
                  bed_size: float = 256.0):
    """Project 3D bed coordinates into (sx, sy, depth) screen coordinates."""
    if mode == "top":
        # Straight top-down view
        margin = size * 0.08
        scale = (size - 2 * margin) / bed_size
        cx_s = size * 0.5
        cy_s = size * 0.5
        half = bed_size * 0.5
        out = []
        for x, y, z in pts:
            sx = cx_s + (x - half) * scale
            sy = cy_s - (y - half) * scale
            out.append((sx, sy, z))
        return out

    # Isometric 3/4 view (azimuth -32 deg, elevation 38 deg)
    az = math.radians(-32.0)
    el = math.radians(38.0)
    ca, sa = math.cos(az), math.sin(az)
    ce, se = math.cos(el), math.sin(el)
    half = bed_size * 0.5

    # Compute projected bounding box of the full build plate + model height
    raw = []
    min_u = min_v = 1e18
    max_u = max_v = -1e18
    for x, y, z in pts:
        rx = x - half
        ry = y - half
        u = rx * ca - ry * sa
        v_ground = rx * sa + ry * ca
        v = v_ground * se + z * ce
        depth = -v_ground * ce + z * se
        raw.append((u, v, depth))
        if u < min_u:
            min_u = u
        if u > max_u:
            max_u = u
        if v < min_v:
            min_v = v
        if v > max_v:
            max_v = v

    span = max(max_u - min_u, max_v - min_v, 1.0)
    scale = (size * 0.86) / span
    mid_u = (min_u + max_u) * 0.5
    mid_v = (min_v + max_v) * 0.5
    cx_s = size * 0.5
    cy_s = size * 0.5
    return [(cx_s + (u - mid_u) * scale, cy_s - (v - mid_v) * scale, d) for u, v, d in raw]


def _render_view(meshes: list[tuple[list[tuple[float, float, float]], list[tuple[int, int, int]], tuple[float, float, float]]],
                 mode: str = "iso", size: int = 512, bed_size: float = 256.0) -> bytearray:
    buf = bytearray(size * size * 4)
    zbuf = [-1e18] * (size * size)

    # Collect bed corners + model vertices so framing covers the full build plate cleanly
    bed_pts = [
        (0.0, 0.0, -0.3), (bed_size, 0.0, -0.3),
        (bed_size, bed_size, -0.3), (0.0, bed_size, -0.3),
    ]
    grid_pts = []
    step = 32.0
    for i in range(0, int(bed_size // step) + 1):
        c = i * step
        grid_pts.extend([(c, 0.0, -0.15), (c, bed_size, -0.15), (0.0, c, -0.15), (bed_size, c, -0.15)])

    all_pts = list(bed_pts) + grid_pts
    mesh_offsets = []
    for verts, _tris, _rgb in meshes:
        mesh_offsets.append(len(all_pts))
        all_pts.extend(verts)

    proj = _project_view(all_pts, mode=mode, size=size, bed_size=bed_size)

    # 1. Draw build plate surface (dark slate blue-gray like Bambu Studio / Cold Plate)
    p0, p1, p2, p3 = proj[0], proj[1], proj[2], proj[3]
    _rasterize_tri(buf, zbuf, size, size, *p0, *p1, *p2, 54, 72, 92, 255)
    _rasterize_tri(buf, zbuf, size, size, *p0, *p2, *p3, 54, 72, 92, 255)

    # Subtle grid lines on build plate
    g_start = 4
    for i in range(0, len(grid_pts), 2):
        a = proj[g_start + i]
        b = proj[g_start + i + 1]
        is_border = (i < 4 or i >= len(grid_pts) - 4)
        col = (110, 145, 180) if is_border else (68, 88, 110)
        _draw_line(buf, zbuf, size, size, *a, *b, *col, 255)

    # 2. Light direction (normalized, upper-front-left)
    lx, ly, lz = -0.35, -0.45, 0.82
    ll = math.sqrt(lx * lx + ly * ly + lz * lz)
    lx, ly, lz = lx / ll, ly / ll, lz / ll

    # 3. Rasterize all mesh triangles with flat directional shading
    for (verts, tris, rgb), off in zip(meshes, mesh_offsets):
        # Lift very dark black slightly so 3D facets/chamfers are legible on small printer screens
        br = max(0.14, rgb[0])
        bg = max(0.14, rgb[1])
        bb = max(0.14, rgb[2])
        # Decimate stride only if a single mesh is extraordinarily huge (>60k tris)
        stride = max(1, len(tris) // 60000) if len(tris) > 60000 else 1
        for idx in range(0, len(tris), stride):
            i0, i1, i2 = tris[idx]
            v0, v1, v2 = verts[i0], verts[i1], verts[i2]
            e1x, e1y, e1z = v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2]
            e2x, e2y, e2z = v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2]
            nx = e1y * e2z - e1z * e2y
            ny = e1z * e2x - e1x * e2z
            nz = e1x * e2y - e1y * e2x
            nl = math.sqrt(nx * nx + ny * ny + nz * nz)
            if nl < 1e-9:
                continue
            nx /= nl
            ny /= nl
            nz /= nl
            # Two-sided diffuse + gentle ambient so white stays crisp & black shows bevels
            ndotl = abs(nx * lx + ny * ly + nz * lz)
            shade = 0.42 + 0.58 * ndotl
            cr = min(255, int(br * shade * 255))
            cg = min(255, int(bg * shade * 255))
            cb = min(255, int(bb * shade * 255))
            q0 = proj[off + i0]
            q1 = proj[off + i1]
            q2 = proj[off + i2]
            _rasterize_tri(buf, zbuf, size, size, *q0, *q1, *q2, cr, cg, cb, 255)

    return buf


def _load_plate_meshes_for_render(threemf_path: Path, plate_idx: int):
    """Load plate meshes grouped by filament color using preview.load_plate_mesh."""
    verts, tris, colours, _plate_name = preview.load_plate_mesh(threemf_path, plate_idx)
    if not verts or not tris:
        return []
    # Normalize multi-plate offset back into [0..256] local bed coordinates
    xs = [v[0] for v in verts]
    ys = [v[1] for v in verts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    # Shift by exact multiples of 307.2 mm (Bambu Studio plate grid step) if off-plate
    ox = math.floor((min_x + max_x) * 0.5 / 307.2) * 307.2 if (min_x < -10.0 or max_x > 266.0) else 0.0
    oy = math.floor((min_y + max_y) * 0.5 / 307.2) * 307.2 if (min_y < -10.0 or max_y > 266.0) else 0.0
    # In Bambu Studio multi-plate grid, Y grows downward in steps of -307.2; bring into [0..256]
    if oy != 0.0:
        cy = (min_y + max_y) * 0.5 - oy
        if cy < 0.0:
            oy -= 307.2
        elif cy > 256.0:
            oy += 307.2
    norm_verts = [(x - ox, y - oy, z) for (x, y, z) in verts]

    by_slot: dict[int, list[tuple[int, int, int]]] = {}
    for i0, i1, i2, slot in tris:
        by_slot.setdefault(slot, []).append((i0, i1, i2))

    meshes = []
    for slot, slot_tris in sorted(by_slot.items()):
        hex_c = colours[slot - 1] if 1 <= slot <= len(colours) else "#cccccc"
        meshes.append((norm_verts, slot_tris, preview.hex_to_rgb(hex_c)))
    return meshes


def render_plate_pngs(threemf_path: Path, plate_idx: int, size: int = 512) -> dict[str, bytes]:
    """Render plate_{N}.png, plate_{N}_small.png, plate_no_light_{N}.png, top_{N}.png."""
    meshes = _load_plate_meshes_for_render(threemf_path, plate_idx)
    iso_rgba = _render_view(meshes, mode="iso", size=size)
    small_rgba = downsample_rgba(iso_rgba, size, size, 4)
    top_rgba = _render_view(meshes, mode="top", size=size)
    iso_png = encode_png_rgba(size, size, iso_rgba)
    small_png = encode_png_rgba(size // 4, size // 4, small_rgba)
    top_png = encode_png_rgba(size, size, top_rgba)
    return {
        f"Metadata/plate_{plate_idx}.png": iso_png,
        f"Metadata/plate_{plate_idx}_small.png": small_png,
        f"Metadata/plate_no_light_{plate_idx}.png": iso_png,
        f"Metadata/top_{plate_idx}.png": top_png,
    }


def _ensure_png_content_type(ct_bytes: bytes) -> bytes:
    ET.register_namespace("", CT_NS)
    root = ET.fromstring(ct_bytes)
    for elem in root.findall(f"{{{CT_NS}}}Default"):
        if elem.attrib.get("Extension", "").lower() == "png":
            return ct_bytes
    ET.SubElement(root, f"{{{CT_NS}}}Default", Extension="png", ContentType="image/png")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _update_rels(rels_bytes: bytes, primary_plate: int) -> bytes:
    ET.register_namespace("", RELS_NS)
    root = ET.fromstring(rels_bytes)
    targets = {
        "http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail": f"/Metadata/plate_{primary_plate}.png",
        "http://schemas.bambulab.com/package/2021/cover-thumbnail-middle": f"/Metadata/plate_{primary_plate}.png",
        "http://schemas.bambulab.com/package/2021/cover-thumbnail-small": f"/Metadata/plate_{primary_plate}_small.png",
    }
    seen = set()
    max_id = 1
    for rel in root.findall(f"{{{RELS_NS}}}Relationship"):
        rid = rel.attrib.get("Id", "")
        if rid.startswith("rel-") and rid[4:].isdigit():
            max_id = max(max_id, int(rid[4:]))
        rtype = rel.attrib.get("Type", "")
        if rtype in targets:
            rel.set("Target", targets[rtype])
            seen.add(rtype)
    for rtype, target in targets.items():
        if rtype not in seen:
            max_id += 1
            ET.SubElement(root, f"{{{RELS_NS}}}Relationship", Target=target, Id=f"rel-{max_id}", Type=rtype)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _update_model_xml(
    model_bytes: bytes,
    primary_plate: int | None = None,
    title: str | None = None,
    description: str | None = None,
    profile_title: str | None = None,
    profile_description: str | None = None,
    designer: str | None = None,
    scrub_origin: bool = False,
) -> bytes:
    ET.register_namespace("", MODEL_NS)
    ET.register_namespace("p", "http://schemas.microsoft.com/3dmanufacturing/production/2015/06")
    ET.register_namespace("BambuStudio", "http://schemas.bambulab.com/package/2021")
    root = ET.fromstring(model_bytes)
    if scrub_origin:
        for meta in list(root.findall(f"{{{MODEL_NS}}}metadata")):
            if meta.attrib.get("name") in STALE_ORIGIN_KEYS:
                root.remove(meta)

    updates: dict[str, str] = {}
    if primary_plate is not None:
        updates["Thumbnail_Middle"] = f"/Metadata/plate_{primary_plate}.png"
        updates["Thumbnail_Small"] = f"/Metadata/plate_{primary_plate}_small.png"
    if title is not None:
        updates["Title"] = title
    if description is not None:
        updates["Description"] = description
    if profile_title is not None:
        updates["ProfileTitle"] = profile_title
    if profile_description is not None:
        updates["ProfileDescription"] = profile_description
    if designer is not None:
        updates["Designer"] = designer
    if any(v is not None for v in (title, description, profile_title, profile_description, designer)) or scrub_origin:
        updates["ModificationDate"] = date.today().isoformat()

    existing = {m.attrib.get("name"): m for m in root.findall(f"{{{MODEL_NS}}}metadata")}
    insert_pos = 0
    for idx, ch in enumerate(list(root)):
        if ch.tag == f"{{{MODEL_NS}}}metadata":
            insert_pos = idx + 1
    for k, v in updates.items():
        if k in existing:
            existing[k].text = v
        else:
            el = ET.Element(f"{{{MODEL_NS}}}metadata", name=k)
            el.text = v
            root.insert(insert_pos, el)
            insert_pos += 1
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _update_model_settings(ms_bytes: bytes, rendered_plates: list[int]) -> bytes:
    root = ET.fromstring(ms_bytes)
    rset = set(rendered_plates)
    for pl in root.findall("plate"):
        pid_el = pl.find("metadata[@key='plater_id']")
        if pid_el is None or not pid_el.attrib.get("value", "").isdigit():
            continue
        pid = int(pid_el.attrib["value"])
        if pid not in rset:
            continue
        entries = {
            "thumbnail_file": f"Metadata/plate_{pid}.png",
            "thumbnail_no_light_file": f"Metadata/plate_no_light_{pid}.png",
            "top_file": f"Metadata/top_{pid}.png",
        }
        existing = {m.attrib.get("key"): m for m in pl.findall("metadata")}
        for k, v in entries.items():
            if k in existing:
                existing[k].set("value", v)
            else:
                ET.SubElement(pl, "metadata", key=k, value=v)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def package_3mf(
    path: Path,
    plates: list[int] | None = None,
    embed_thumbnails: bool = True,
    title: str | None = None,
    description: str | None = None,
    profile_title: str | None = None,
    profile_description: str | None = None,
    designer: str | None = None,
    scrub_origin: bool = False,
    size: int = 512,
) -> dict:
    """In-place update of a .3mf or .gcode.3mf with 3D thumbnails and clean metadata."""
    path = Path(path).expanduser().resolve()
    with zipfile.ZipFile(path, "r") as zf:
        files = {name: zf.read(name) for name in zf.namelist()}

    # Discover target plates if omitted
    target_plates = list(plates) if plates else []
    if not target_plates and "Metadata/model_settings.config" in files:
        ms_root = ET.fromstring(files["Metadata/model_settings.config"])
        for pl in ms_root.findall("plate"):
            pid_el = pl.find("metadata[@key='plater_id']")
            if pid_el is not None and pid_el.attrib.get("value", "").isdigit():
                target_plates.append(int(pid_el.attrib["value"]))
    if not target_plates:
        target_plates = [1]

    rendered = []
    if embed_thumbnails:
        for pid in target_plates:
            pngs = render_plate_pngs(path, pid, size=size)
            files.update(pngs)
            rendered.append(pid)

    primary_plate = rendered[0] if rendered else None
    if "[Content_Types].xml" in files and rendered:
        files["[Content_Types].xml"] = _ensure_png_content_type(files["[Content_Types].xml"])
    if "_rels/.rels" in files and primary_plate is not None:
        files["_rels/.rels"] = _update_rels(files["_rels/.rels"], primary_plate)
    if "Metadata/model_settings.config" in files and rendered:
        files["Metadata/model_settings.config"] = _update_model_settings(files["Metadata/model_settings.config"], rendered)
    if "3D/3dmodel.model" in files:
        files["3D/3dmodel.model"] = _update_model_xml(
            files["3D/3dmodel.model"],
            primary_plate=primary_plate,
            title=title,
            description=description,
            profile_title=profile_title,
            profile_description=profile_description,
            designer=designer,
            scrub_origin=scrub_origin,
        )

    # Atomic replace
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp.3mf", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as dst:
            for name, data in files.items():
                dst.writestr(name, data)
        tmp_path.replace(path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()

    return {
        "file": str(path),
        "rendered_plates": rendered,
        "scrubbed_origin": scrub_origin,
        "title": title,
    }
