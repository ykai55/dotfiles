#!/usr/bin/env python3
"""Generate a self-contained, zero-CDN interactive WebGL 3D preview HTML from a Bambu Studio .3mf file.

Designed for Orca inline visuals (orca-chat-visuals):
- Saves a single complete HTML file (< 512 KB) directly into ORCA_CHAT_SCRATCH_DIR (or --out).
- Uses voxel vertex-clustering decimation + Uint16 quantization + zlib/base64 + browser DecompressionStream.
- Zero external CDN dependencies; respects Orca theme CSS variables with fallbacks.
"""

import argparse
import base64
from html import escape
import re
import json
import math
import os
import pathlib
import struct
import xml.etree.ElementTree as ET
import zipfile
import zlib

NS = {
    "m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02",
    "p": "http://schemas.microsoft.com/3dmanufacturing/production/2015/06",
}

PAINT_TO_SLOT = {"4": 1, "8": 2, "0C": 3, "1C": 4, "2C": 5, "3C": 6}


def hex_to_rgb(h: str) -> tuple[float, float, float]:
    h = (h or "#cccccc").strip().lstrip("#")
    if len(h) >= 6:
        return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0)
    return (0.8, 0.8, 0.8)


def apply_tf(tf: list[float], x: float, y: float, z: float) -> tuple[float, float, float]:
    return (
        tf[0] * x + tf[3] * y + tf[6] * z + tf[9],
        tf[1] * x + tf[4] * y + tf[7] * z + tf[10],
        tf[2] * x + tf[5] * y + tf[8] * z + tf[11],
    )


def load_plate_mesh(threemf_path: pathlib.Path, plate_idx: int, override_color: str | None = None):
    if plate_idx < 1:
        raise ValueError("Plate numbers start at 1")
    with zipfile.ZipFile(threemf_path) as z:
        names = set(z.namelist())
        cfg = json.loads(z.read("Metadata/project_settings.config").decode("utf-8")) if "Metadata/project_settings.config" in names else {}
        colours = cfg.get("filament_colour", ["#d9a441"])

        # Determine objects & extruders on requested plate
        ms = ET.fromstring(z.read("Metadata/model_settings.config").decode("utf-8")) if "Metadata/model_settings.config" in names else None
        obj_ext = {}
        part_ext = {}
        plate_oids = None
        plate_name = ""
        if ms is not None:
            for obj in ms.findall("object"):
                oid = obj.attrib.get("id")
                ext = next((m.attrib["value"] for m in obj.findall("metadata") if m.attrib.get("key") == "extruder"), "1")
                obj_ext[oid] = int(ext)
                for part in obj.findall("part"):
                    for m in part.findall("metadata"):
                        if m.get("key") == "extruder" and int(m.get("value")) > 0:
                            part_ext[oid, part.get("id")] = int(m.get("value"))
            plates = ms.findall("plate")
            if plates:
                for pl in plates:
                    pid = next((m.attrib["value"] for m in pl.findall("metadata") if m.attrib.get("key") == "plater_id"), "1")
                    if int(pid) == plate_idx:
                        plate_name = next((m.attrib["value"] for m in pl.findall("metadata") if m.attrib.get("key") == "plater_name"), "")
                        plate_oids = []
                        for mi in pl.findall("model_instance"):
                            oid = next((m.attrib["value"] for m in mi.findall("metadata") if m.attrib.get("key") == "object_id"), None)
                            iid = next((m.attrib["value"] for m in mi.findall("metadata") if m.attrib.get("key") == "instance_id"), "0")
                            if oid:
                                plate_oids.append((oid, int(iid)))
                        break
                if plate_oids is None:
                    raise ValueError(f"Plate {plate_idx} does not exist")

        if plate_oids is None and plate_idx != 1:
            raise ValueError("No plate metadata for requested plate")

        mroot = ET.fromstring(z.read("3D/3dmodel.model").decode("utf-8"))
        build_items = mroot.findall(".//m:build/m:item", NS)
        # Group build items by objectid in order to resolve instance_id
        items_by_oid: dict[str, list[ET.Element]] = {}
        for it in build_items:
            items_by_oid.setdefault(it.attrib["objectid"], []).append(it)

        selected_items = []
        if plate_oids is not None:
            for oid, iid in plate_oids:
                lst = items_by_oid.get(oid, [])
                if 0 <= iid < len(lst):
                    selected_items.append(lst[iid])
                else:
                    raise ValueError("Missing build instance")
        else:
            selected_items = build_items

        verts: list[tuple[float, float, float]] = []
        tris: list[tuple[int, int, int, int]] = []  # v0, v1, v2, slot (1-based)
        model_cache: dict[str, ET.Element] = {}

        for it in selected_items:
            oid = it.attrib["objectid"]
            tf = list(map(float, it.attrib.get("transform", "1 0 0 0 1 0 0 0 1 0 0 0").split()))
            default_slot = obj_ext.get(oid) or 1
            obj_el = mroot.find(f".//m:object[@id='{oid}']", NS)
            if obj_el is None:
                raise ValueError("Missing build object")
            comps = obj_el.findall(".//m:component", NS)
            if comps:
                for comp in comps:
                    cpath = comp.attrib.get(f"{{{NS['p']}}}path", "").lstrip("/")
                    cid = comp.attrib.get("objectid")
                    ctf = list(map(float, comp.attrib.get("transform", "1 0 0 0 1 0 0 0 1 0 0 0").split()))
                    if cpath and cpath in names:
                        if cpath not in model_cache:
                            model_cache[cpath] = ET.fromstring(z.read(cpath).decode("utf-8"))
                        oroot = model_cache[cpath]
                        mo = oroot.find(f".//m:object[@id='{cid}']", NS) if cid else oroot.find(".//m:object", NS)
                    else:
                        mo = mroot.find(f".//m:object[@id='{cid}']", NS)
                    if mo is None:
                        raise ValueError("Missing component")
                    part_slot = part_ext.get((oid, cid), default_slot)
                    base_idx = len(verts)
                    for v in mo.findall(".//m:vertex", NS):
                        x1, y1, z1 = apply_tf(ctf, float(v.attrib["x"]), float(v.attrib["y"]), float(v.attrib["z"]))
                        verts.append(apply_tf(tf, x1, y1, z1))
                    for t in mo.findall(".//m:triangle", NS):
                        pc = t.attrib.get("paint_color")
                        slot = PAINT_TO_SLOT.get(pc, part_slot)
                        tris.append((base_idx + int(t.attrib["v1"]), base_idx + int(t.attrib["v2"]), base_idx + int(t.attrib["v3"]), slot))
            else:
                base_idx = len(verts)
                for v in obj_el.findall(".//m:vertex", NS):
                    verts.append(apply_tf(tf, float(v.attrib["x"]), float(v.attrib["y"]), float(v.attrib["z"])))
                for t in obj_el.findall(".//m:triangle", NS):
                    pc = t.attrib.get("paint_color")
                    slot = PAINT_TO_SLOT.get(pc, default_slot) if pc else default_slot
                    tris.append((base_idx + int(t.attrib["v1"]), base_idx + int(t.attrib["v2"]), base_idx + int(t.attrib["v3"]), slot))

    if not verts or not tris:
        raise ValueError("No mesh on requested plate")
    if override_color:
        colours = [override_color] * max(len(colours), 6)
    if any(not re.fullmatch(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", c) for c in colours):
        raise ValueError("Invalid filament color")
    if max(t[3] for t in tris) > len(colours):
        raise ValueError("Missing filament color for selected slot")
    return verts, tris, colours, plate_name


def decimate_mesh(verts, tris, target_tris: int = 22000):
    if len(tris) <= target_tris:
        return verts, tris

    xs = [v[0] for v in verts]
    ys = [v[1] for v in verts]
    zs = [v[2] for v in verts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    min_z, max_z = min(zs), max(zs)
    span = max(max_x - min_x, max_y - min_y, max_z - min_z, 1e-3)

    # Binary search voxel cell size so resulting triangle count is close to target_tris
    lo, hi = span / 600.0, span / 20.0
    best = (verts, tris)
    for _ in range(10):
        cell = (lo + hi) * 0.5
        inv = 1.0 / cell
        cell_sum = {}
        v_map = [0] * len(verts)
        cell_id = {}
        for i, (x, y, z) in enumerate(verts):
            key = (int((x - min_x) * inv), int((y - min_y) * inv), int((z - min_z) * inv))
            cid = cell_id.get(key)
            if cid is None:
                cid = len(cell_id)
                cell_id[key] = cid
                cell_sum[cid] = [x, y, z, 1]
            else:
                s = cell_sum[cid]
                s[0] += x; s[1] += y; s[2] += z; s[3] += 1
            v_map[i] = cid
        new_tris = []
        seen = set()
        for a, b, c, slot in tris:
            na, nb, nc = v_map[a], v_map[b], v_map[c]
            if na == nb or nb == nc or na == nc:
                continue
            key = (na, nb, nc)
            if key in seen:
                continue
            seen.add(key)
            new_tris.append((na, nb, nc, slot))
        new_verts = [(0.0, 0.0, 0.0)] * len(cell_id)
        for cid, (sx, sy, sz, cnt) in cell_sum.items():
            new_verts[cid] = (sx / cnt, sy / cnt, sz / cnt)
        best = (new_verts, new_tris)
        if len(new_tris) > target_tris:
            lo = cell
        else:
            hi = cell
            if target_tris * 0.65 <= len(new_tris) <= target_tris:
                break
    return best


def pack_mesh_b64(verts, tris, colours):
    xs = [v[0] for v in verts]
    ys = [v[1] for v in verts]
    zs = [v[2] for v in verts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    min_z, max_z = min(zs), max(zs)
    dx, dy, dz = max_x - min_x, max_y - min_y, max_z - min_z
    cx, cy = (min_x + max_x) * 0.5, (min_y + max_y) * 0.5

    # Center XY at 0, Z resting on 0
    scale_x = dx if dx > 1e-6 else 1.0
    scale_y = dy if dy > 1e-6 else 1.0
    scale_z = dz if dz > 1e-6 else 1.0

    # Quantize positions to uint16 [0..65535]
    vbuf = bytearray(len(verts) * 6)
    for i, (x, y, z) in enumerate(verts):
        qx = max(0, min(65535, int(round((x - min_x) / scale_x * 65535))))
        qy = max(0, min(65535, int(round((y - min_y) / scale_y * 65535))))
        qz = max(0, min(65535, int(round((z - min_z) / scale_z * 65535))))
        struct.pack_into("<HHH", vbuf, i * 6, qx, qy, qz)

    # Check if multi-color
    slots_used = sorted(set(t[3] for t in tris))
    multi = len(slots_used) > 1
    use_u32 = len(verts) > 65535

    if use_u32:
        ibuf = bytearray(len(tris) * 12)
        for i, (a, b, c, _) in enumerate(tris):
            struct.pack_into("<III", ibuf, i * 12, a, b, c)
    else:
        ibuf = bytearray(len(tris) * 6)
        for i, (a, b, c, _) in enumerate(tris):
            struct.pack_into("<HHH", ibuf, i * 6, a, b, c)

    sbuf = bytearray(len(tris)) if multi else bytearray()
    if multi:
        for i, (_, _, _, slot) in enumerate(tris):
            sbuf[i] = max(0, min(255, slot - 1))

    payload = zlib.compress(bytes(vbuf) + bytes(ibuf) + bytes(sbuf), level=9)
    b64 = base64.b64encode(payload).decode("ascii")
    meta = {
        "nVerts": len(verts),
        "nTris": len(tris),
        "useU32": use_u32,
        "multi": multi,
        "dx": round(dx, 2),
        "dy": round(dy, 2),
        "dz": round(dz, 2),
        "colours": [list(hex_to_rgb(c)) for c in colours],
        "defaultSlot": max(0, slots_used[0] - 1) if slots_used else 0,
    }
    return b64, meta


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
html,body{
  background:var(--background,#ffffff);
  color:var(--foreground,#171717);
  font-family:var(--font-sans,-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif);
  font-size:13px;
  line-height:1.4;
}
.viewer-wrap{
  width:100%;
  background:var(--card,#f8fafc);
  border-radius:var(--radius,10px);
  overflow:hidden;
}
.topbar{
  display:flex;
  flex-wrap:wrap;
  align-items:center;
  justify-content:space-between;
  gap:8px;
  padding:10px 14px;
  border-bottom:1px solid var(--border,#e5e7eb);
}
.title-grp{display:flex;flex-direction:column;gap:2px}
.title-main{font-weight:600;font-size:14px;color:var(--card-foreground,#0f172a)}
.title-sub{font-size:12px;color:var(--muted-foreground,#64748b);font-family:var(--font-mono,ui-monospace,monospace)}
.controls{display:flex;flex-wrap:wrap;gap:6px}
.btn{
  appearance:none;
  border:1px solid var(--border,#d4d4d8);
  background:var(--background,#ffffff);
  color:var(--foreground,#171717);
  border-radius:calc(var(--radius,8px) - 2px);
  padding:4px 9px;
  font-size:12px;
  cursor:pointer;
  transition:background .12s,color .12s,border-color .12s;
}
.btn:hover{background:var(--accent,#f1f5f9);color:var(--accent-foreground,#0f172a)}
.btn.active{
  background:var(--primary,#d97706);
  color:var(--primary-foreground,#ffffff);
  border-color:var(--primary,#d97706);
}
.stage{
  position:relative;
  width:100%;
  height:410px;
  background:radial-gradient(ellipse at 50% 42%, #242936 0%, #14171f 75%, #0d1016 100%);
  cursor:grab;
  user-select:none;
  touch-action:none;
}
.stage:active{cursor:grabbing}
canvas{display:block;width:100%;height:100%}
.hud-bl{
  position:absolute;left:12px;bottom:10px;
  font-size:11px;color:rgba(255,255,255,.72);
  background:rgba(15,18,26,.55);
  padding:4px 8px;border-radius:6px;
  pointer-events:none;
}
.hud-br{
  position:absolute;right:12px;bottom:10px;
  display:flex;gap:8px;align-items:center;
  font-size:11px;color:rgba(255,255,255,.85);
  background:rgba(15,18,26,.6);
  padding:4px 9px;border-radius:6px;
  font-family:var(--font-mono,ui-monospace,monospace);
  pointer-events:none;
}
.swatch{display:inline-block;width:10px;height:10px;border-radius:50%;border:1px solid rgba(255,255,255,.4)}
.footer-bar{
  display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px;
  padding:8px 14px;
  border-top:1px solid var(--border,#e5e7eb);
  font-size:12px;
  color:var(--muted-foreground,#64748b);
}
</style>
</head>
<body>
<div class="viewer-wrap">
  <div class="topbar">
    <div class="title-grp">
      <div class="title-main">__TITLE__</div>
      <div class="title-sub">__SUBTITLE__</div>
    </div>
    <div class="controls">
      <button class="btn" data-view="iso">等轴</button>
      <button class="btn" data-view="front">正面</button>
      <button class="btn" data-view="side">侧面</button>
      <button class="btn" data-view="top">顶视</button>
      <button class="btn active" id="btnAuto">自动旋转</button>
      <button class="btn active" id="btnGrid">热床网格</button>
      __PHONE_BTN__
      <button class="btn" id="btnWire">线框</button>
    </div>
  </div>
  <div class="stage" id="stage">
    <canvas id="gl"></canvas>
    <div class="hud-bl">左键拖拽旋转 · 滚轮缩放 · 右键/Shift拖拽平移</div>
    <div class="hud-br" id="hudInfo">加载 3D 网格中…</div>
  </div>
  <div class="footer-bar">
    <span>__FOOTER_LEFT__</span>
    <span>__FOOTER_RIGHT__</span>
  </div>
</div>

<script>
(async function(){
  const META = __META_JSON__;
  const B64 = "__DATA_B64__";
  const SILK = __IS_SILK__;
  const SHOW_PHONE_OPT = __SHOW_PHONE__;

  // Decode zlib-compressed binary mesh
  const binStr = atob(B64);
  const comp = new Uint8Array(binStr.length);
  for (let i = 0; i < binStr.length; i++) comp[i] = binStr.charCodeAt(i);
  const ds = new DecompressionStream("deflate");
  const writer = ds.writable.getWriter();
  writer.write(comp);
  writer.close();
  const raw = new Uint8Array(await new Response(ds.readable).arrayBuffer());

  const nV = META.nVerts, nT = META.nTris;
  const vBytes = nV * 6;
  const iBytes = nT * (META.useU32 ? 12 : 6);
  const qv = new Uint16Array(raw.buffer, 0, nV * 3);
  const idx = META.useU32 ? new Uint32Array(raw.buffer.slice(vBytes, vBytes + iBytes)) : new Uint16Array(raw.buffer, vBytes, nT * 3);
  const slots = META.multi ? new Uint8Array(raw.buffer, vBytes + iBytes, nT) : null;

  const { dx, dy, dz, colours, defaultSlot } = META;
  const maxDim = Math.max(dx, dy, dz, 1);

  // Dequantize vertices: center XY at 0, Z resting on 0
  const pos = new Float32Array(nV * 3);
  for (let i = 0; i < nV; i++) {
    pos[i*3]   = (qv[i*3]   / 65535.0 - 0.5) * dx;
    pos[i*3+1] = (qv[i*3+1] / 65535.0 - 0.5) * dy;
    pos[i*3+2] = (qv[i*3+2] / 65535.0) * dz;
  }

  // Build non-indexed flat/smooth-blended vertex buffers for crisp shading + per-triangle color
  const triPos = new Float32Array(nT * 9);
  const triNrm = new Float32Array(nT * 9);
  const triCol = new Float32Array(nT * 9);

  // First accumulate smooth vertex normals
  const vNrm = new Float32Array(nV * 3);
  for (let t = 0; t < nT; t++) {
    const a = idx[t*3], b = idx[t*3+1], c = idx[t*3+2];
    const ax = pos[a*3], ay = pos[a*3+1], az = pos[a*3+2];
    const bx = pos[b*3], by = pos[b*3+1], bz = pos[b*3+2];
    const cx = pos[c*3], cy = pos[c*3+1], cz = pos[c*3+2];
    const ux = bx - ax, uy = by - ay, uz = bz - az;
    const vx = cx - ax, vy = cy - ay, vz = cz - az;
    const nx = uy*vz - uz*vy, ny = uz*vx - ux*vz, nz = ux*vy - uy*vx;
    vNrm[a*3]+=nx; vNrm[a*3+1]+=ny; vNrm[a*3+2]+=nz;
    vNrm[b*3]+=nx; vNrm[b*3+1]+=ny; vNrm[b*3+2]+=nz;
    vNrm[c*3]+=nx; vNrm[c*3+1]+=ny; vNrm[c*3+2]+=nz;
  }
  for (let i = 0; i < nV; i++) {
    const l = Math.hypot(vNrm[i*3], vNrm[i*3+1], vNrm[i*3+2]) || 1;
    vNrm[i*3]/=l; vNrm[i*3+1]/=l; vNrm[i*3+2]/=l;
  }

  for (let t = 0; t < nT; t++) {
    const a = idx[t*3], b = idx[t*3+1], c = idx[t*3+2];
    const ax = pos[a*3], ay = pos[a*3+1], az = pos[a*3+2];
    const bx = pos[b*3], by = pos[b*3+1], bz = pos[b*3+2];
    const cx = pos[c*3], cy = pos[c*3+1], cz = pos[c*3+2];
    const ux = bx - ax, uy = by - ay, uz = bz - az;
    const vx = cx - ax, vy = cy - ay, vz = cz - az;
    let fnx = uy*vz - uz*vy, fny = uz*vx - ux*vz, fnz = ux*vy - uy*vx;
    const fl = Math.hypot(fnx, fny, fnz) || 1;
    fnx /= fl; fny /= fl; fnz /= fl;

    const col = colours[(slots ? slots[t] : defaultSlot)] || [0.88, 0.68, 0.25];
    const ids = [a, b, c];
    for (let k = 0; k < 3; k++) {
      const vi = ids[k];
      const o = t * 9 + k * 3;
      triPos[o] = pos[vi*3]; triPos[o+1] = pos[vi*3+1]; triPos[o+2] = pos[vi*3+2];
      // Use smooth normal where angle < 42 deg, else crisp crease normal
      const dot = vNrm[vi*3]*fnx + vNrm[vi*3+1]*fny + vNrm[vi*3+2]*fnz;
      if (dot > 0.74) {
        triNrm[o] = vNrm[vi*3]; triNrm[o+1] = vNrm[vi*3+1]; triNrm[o+2] = vNrm[vi*3+2];
      } else {
        triNrm[o] = fnx; triNrm[o+1] = fny; triNrm[o+2] = fnz;
      }
      triCol[o] = col[0]; triCol[o+1] = col[1]; triCol[o+2] = col[2];
    }
  }

  // WebGL setup
  const canvas = document.getElementById("gl");
  const stage = document.getElementById("stage");
  const gl = canvas.getContext("webgl", { antialias: true, alpha: true });
  if (!gl) {
    document.getElementById("hudInfo").textContent = "WebGL 不可用";
    return;
  }

  function compile(type, src) {
    const sh = gl.createShader(type);
    gl.shaderSource(sh, src);
    gl.compileShader(sh);
    return sh;
  }
  function makeProg(vs, fs) {
    const p = gl.createProgram();
    gl.attachShader(p, compile(gl.VERTEX_SHADER, vs));
    gl.attachShader(p, compile(gl.FRAGMENT_SHADER, fs));
    gl.linkProgram(p);
    return p;
  }

  // Main PBR-inspired Silk/PLA mesh shader
  const meshProg = makeProg(`
    attribute vec3 aPos;
    attribute vec3 aNrm;
    attribute vec3 aCol;
    uniform mat4 uMVP;
    uniform mat4 uModel;
    varying vec3 vNrm;
    varying vec3 vWorld;
    varying vec3 vCol;
    void main() {
      vec4 w = uModel * vec4(aPos, 1.0);
      vWorld = w.xyz;
      vNrm = normalize(mat3(uModel) * aNrm);
      vCol = aCol;
      gl_Position = uMVP * vec4(aPos, 1.0);
    }
  `, `
    precision mediump float;
    varying vec3 vNrm;
    varying vec3 vWorld;
    varying vec3 vCol;
    uniform vec3 uCamPos;
    uniform float uSilk;
    uniform float uAlpha;
    void main() {
      vec3 N = normalize(vNrm);
      if (!gl_FrontFacing) N = -N;
      vec3 V = normalize(uCamPos - vWorld);

      vec3 L1 = normalize(vec3(0.6, -0.7, 0.85));
      vec3 L2 = normalize(vec3(-0.75, 0.55, 0.45));
      vec3 L3 = normalize(vec3(0.1, 0.85, 0.5));

      float d1 = max(dot(N, L1), 0.0);
      float d2 = max(dot(N, L2), 0.0);
      float d3 = max(dot(N, L3), 0.0);

      vec3 H1 = normalize(L1 + V);
      vec3 H2 = normalize(L2 + V);
      float specPow = mix(28.0, 64.0, uSilk);
      float s1 = pow(max(dot(N, H1), 0.0), specPow);
      float s2 = pow(max(dot(N, H2), 0.0), specPow * 0.6);

      // Anisotropic silk sheen along Z layers + Fresnel rim
      float fres = pow(1.0 - max(dot(N, V), 0.0), 2.8);
      float band = mix(1.0, 0.88 + 0.24 * abs(N.z), uSilk);

      vec3 base = vCol;
      vec3 specCol = mix(vec3(1.0), base * 0.65 + vec3(0.55, 0.48, 0.32), uSilk);
      vec3 ambient = base * (0.28 + 0.10 * (N.z * 0.5 + 0.5));
      vec3 diff = base * (d1 * 0.68 + d2 * 0.28 + d3 * 0.18) * band;
      vec3 spec = specCol * (s1 * mix(0.28, 0.78, uSilk) + s2 * mix(0.10, 0.35, uSilk));
      vec3 rim = specCol * fres * mix(0.15, 0.42, uSilk);

      vec3 rgb = ambient + diff + spec + rim;
      rgb = rgb / (rgb + vec3(0.85));
      rgb = pow(clamp(rgb * 1.35, 0.0, 1.0), vec3(0.95));
      gl_FragColor = vec4(rgb, uAlpha);
    }
  `);

  // Flat line shader for grid & wireframe & phone ghost
  const lineProg = makeProg(`
    attribute vec3 aPos;
    uniform mat4 uMVP;
    void main() { gl_Position = uMVP * vec4(aPos, 1.0); }
  `, `
    precision mediump float;
    uniform vec4 uColor;
    void main() { gl_FragColor = uColor; }
  `);

  function mkBuf(arr) {
    const b = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, b);
    gl.bufferData(gl.ARRAY_BUFFER, arr, gl.STATIC_DRAW);
    return b;
  }
  const bPos = mkBuf(triPos), bNrm = mkBuf(triNrm), bCol = mkBuf(triCol);

  // Build 256x256 X2D build plate grid
  const gridVerts = [];
  const halfBed = 128;
  for (let p = -halfBed; p <= halfBed; p += 16) {
    gridVerts.push(p, -halfBed, 0, p, halfBed, 0);
    gridVerts.push(-halfBed, p, 0, halfBed, p, 0);
  }
  const bGrid = mkBuf(new Float32Array(gridVerts));
  const nGrid = gridVerts.length / 3;

  // Build wireframe edges (subset if huge, or full)
  const wireArr = new Float32Array(nT * 18);
  for (let t = 0; t < nT; t++) {
    const o = t * 9, wo = t * 18;
    // a-b, b-c, c-a
    wireArr[wo]=triPos[o]; wireArr[wo+1]=triPos[o+1]; wireArr[wo+2]=triPos[o+2];
    wireArr[wo+3]=triPos[o+3]; wireArr[wo+4]=triPos[o+4]; wireArr[wo+5]=triPos[o+5];
    wireArr[wo+6]=triPos[o+3]; wireArr[wo+7]=triPos[o+4]; wireArr[wo+8]=triPos[o+5];
    wireArr[wo+9]=triPos[o+6]; wireArr[wo+10]=triPos[o+7]; wireArr[wo+11]=triPos[o+8];
    wireArr[wo+12]=triPos[o+6]; wireArr[wo+13]=triPos[o+7]; wireArr[wo+14]=triPos[o+8];
    wireArr[wo+15]=triPos[o]; wireArr[wo+16]=triPos[o+1]; wireArr[wo+17]=triPos[o+2];
  }
  const bWire = mkBuf(wireArr);

  // Optional smartphone ghost box (75mm W x 155mm H x 10.5mm thick, tilted ~68 deg resting inside stand)
  let bPhoneFill = null, bPhoneLine = null, nPhoneFill = 0, nPhoneLine = 0;
  if (SHOW_PHONE_OPT) {
    const pw = 75, ph = 155, pt = 10.5;
    const tilt = 22 * Math.PI / 180; // tilted back 22 deg from vertical
    const ct = Math.cos(tilt), st = Math.sin(tilt);
    // Resting bottom edge near y = -12mm (between ingot and spatula), z = 6mm
    const yOff = -10, zOff = 6.5;
    function xf(x, y, z) {
      return [x, y*ct + z*st + yOff, -y*st + z*ct + zOff];
    }
    const c = [
      xf(-pw/2, -pt/2, 0),  xf(pw/2, -pt/2, 0),  xf(pw/2, pt/2, 0),  xf(-pw/2, pt/2, 0),
      xf(-pw/2, -pt/2, ph), xf(pw/2, -pt/2, ph), xf(pw/2, pt/2, ph), xf(-pw/2, pt/2, ph),
    ];
    const fidx = [0,1,2,0,2,3, 4,6,5,4,7,6, 0,4,5,0,5,1, 2,6,7,2,7,3, 0,3,7,0,7,4, 1,5,6,1,6,2];
    const pf = [];
    for (const i of fidx) pf.push(...c[i]);
    bPhoneFill = mkBuf(new Float32Array(pf));
    nPhoneFill = pf.length / 3;
    const eidx = [0,1,1,2,2,3,3,0, 4,5,5,6,6,7,7,4, 0,4,1,5,2,6,3,7];
    const pl = [];
    for (const i of eidx) pl.push(...c[i]);
    bPhoneLine = mkBuf(new Float32Array(pl));
    nPhoneLine = pl.length / 3;
  }

  // Matrix helpers (column-major)
  function mul(a, b) {
    const o = new Float32Array(16);
    for (let c = 0; c < 4; c++)
      for (let r = 0; r < 4; r++)
        o[c*4+r] = a[r]*b[c*4] + a[4+r]*b[c*4+1] + a[8+r]*b[c*4+2] + a[12+r]*b[c*4+3];
    return o;
  }
  function persp(fov, asp, n, f) {
    const t = 1 / Math.tan(fov / 2), nf = 1 / (n - f);
    return new Float32Array([t/asp,0,0,0, 0,t,0,0, 0,0,(f+n)*nf,-1, 0,0,2*f*n*nf,0]);
  }
  function lookAt(eye, tgt, up) {
    let zx = eye[0]-tgt[0], zy = eye[1]-tgt[1], zz = eye[2]-tgt[2];
    let l = Math.hypot(zx,zy,zz)||1; zx/=l; zy/=l; zz/=l;
    let xx = up[1]*zz - up[2]*zy, xy = up[2]*zx - up[0]*zz, xz = up[0]*zy - up[1]*zx;
    l = Math.hypot(xx,xy,xz)||1; xx/=l; xy/=l; xz/=l;
    const yx = zy*xz - zz*xy, yy = zz*xx - zx*xz, yz = zx*xy - zy*xx;
    return new Float32Array([
      xx, yx, zx, 0,
      xy, yy, zy, 0,
      xz, yz, zz, 0,
      -(xx*eye[0]+xy*eye[1]+xz*eye[2]),
      -(yx*eye[0]+yy*eye[1]+yz*eye[2]),
      -(zx*eye[0]+zy*eye[1]+zz*eye[2]),
      1
    ]);
  }
  const IDENT = new Float32Array([1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1]);

  // Camera state
  let yaw = -0.65, pitch = 0.42, dist = maxDim * 2.15;
  let target = [0, 0, dz * 0.45];
  let autoRot = true, showGrid = true, showWire = false, showPhone = false;

  // Interactions
  let dragMode = 0, lx = 0, ly = 0;
  stage.addEventListener("contextmenu", e => e.preventDefault());
  stage.addEventListener("pointerdown", e => {
    stage.setPointerCapture(e.pointerId);
    dragMode = (e.button === 2 || e.shiftKey) ? 2 : 1;
    lx = e.clientX; ly = e.clientY;
    autoRot = false;
    document.getElementById("btnAuto").classList.remove("active");
  });
  stage.addEventListener("pointermove", e => {
    if (!dragMode) return;
    const dxm = e.clientX - lx, dym = e.clientY - ly;
    lx = e.clientX; ly = e.clientY;
    if (dragMode === 1) {
      yaw -= dxm * 0.008;
      pitch = Math.max(-1.45, Math.min(1.48, pitch + dym * 0.008));
    } else {
      const s = dist * 0.0014;
      const rx = Math.cos(yaw), ry = Math.sin(yaw);
      target[0] -= dxm * s * (-ry);
      target[1] -= dxm * s * (rx);
      target[2] += dym * s;
    }
  });
  stage.addEventListener("pointerup", () => { dragMode = 0; });
  stage.addEventListener("wheel", e => {
    e.preventDefault();
    dist = Math.max(maxDim * 0.55, Math.min(maxDim * 6.0, dist * Math.exp(e.deltaY * 0.0012)));
  }, { passive: false });

  document.querySelectorAll("[data-view]").forEach(b => b.addEventListener("click", () => {
    const v = b.dataset.view;
    autoRot = false;
    document.getElementById("btnAuto").classList.remove("active");
    target = [0, 0, dz * 0.45];
    dist = maxDim * 2.15;
    if (v === "iso")   { yaw = -0.65; pitch = 0.42; }
    if (v === "front") { yaw = -Math.PI/2; pitch = 0.12; }
    if (v === "side")  { yaw = 0.0; pitch = 0.12; }
    if (v === "top")   { yaw = -Math.PI/2; pitch = 1.46; }
  }));
  document.getElementById("btnAuto").addEventListener("click", function(){
    autoRot = !autoRot; this.classList.toggle("active", autoRot);
  });
  document.getElementById("btnGrid").addEventListener("click", function(){
    showGrid = !showGrid; this.classList.toggle("active", showGrid);
  });
  document.getElementById("btnWire").addEventListener("click", function(){
    showWire = !showWire; this.classList.toggle("active", showWire);
  });
  const btnPhone = document.getElementById("btnPhone");
  if (btnPhone) {
    btnPhone.addEventListener("click", function(){
      showPhone = !showPhone; this.classList.toggle("active", showPhone);
    });
  }

  document.getElementById("hudInfo").innerHTML =
    `<span class="swatch" style="background:__SWATCH__"></span>` +
    `${dx.toFixed(1)} × ${dy.toFixed(1)} × ${dz.toFixed(1)} mm · ${(nT/1000).toFixed(1)}k 面`;

  function resize() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = Math.floor(stage.clientWidth * dpr), h = Math.floor(stage.clientHeight * dpr);
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w; canvas.height = h;
    }
  }

  let lastT = performance.now();
  function frame(now) {
    const dt = Math.min(0.05, (now - lastT) / 1000);
    lastT = now;
    if (autoRot) yaw += dt * 0.42;

    resize();
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.enable(gl.DEPTH_TEST);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);

    const eye = [
      target[0] + dist * Math.cos(pitch) * Math.cos(yaw),
      target[1] + dist * Math.cos(pitch) * Math.sin(yaw),
      target[2] + dist * Math.sin(pitch)
    ];
    const P = persp(40 * Math.PI / 180, canvas.width / Math.max(1, canvas.height), 0.5, maxDim * 25);
    const V = lookAt(eye, target, [0, 0, 1]);
    const MVP = mul(P, V);

    // 1. Build plate grid
    if (showGrid) {
      gl.useProgram(lineProg);
      gl.uniformMatrix4fv(gl.getUniformLocation(lineProg, "uMVP"), false, MVP);
      gl.uniform4f(gl.getUniformLocation(lineProg, "uColor"), 0.45, 0.62, 0.85, 0.22);
      const loc = gl.getAttribLocation(lineProg, "aPos");
      gl.bindBuffer(gl.ARRAY_BUFFER, bGrid);
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, 3, gl.FLOAT, false, 0, 0);
      gl.drawArrays(gl.LINES, 0, nGrid);
    }

    // 2. Main 3D mesh
    gl.useProgram(meshProg);
    gl.uniformMatrix4fv(gl.getUniformLocation(meshProg, "uMVP"), false, MVP);
    gl.uniformMatrix4fv(gl.getUniformLocation(meshProg, "uModel"), false, IDENT);
    gl.uniform3fv(gl.getUniformLocation(meshProg, "uCamPos"), new Float32Array(eye));
    gl.uniform1f(gl.getUniformLocation(meshProg, "uSilk"), SILK ? 1.0 : 0.0);
    gl.uniform1f(gl.getUniformLocation(meshProg, "uAlpha"), 1.0);

    const aP = gl.getAttribLocation(meshProg, "aPos");
    const aN = gl.getAttribLocation(meshProg, "aNrm");
    const aC = gl.getAttribLocation(meshProg, "aCol");
    gl.bindBuffer(gl.ARRAY_BUFFER, bPos); gl.enableVertexAttribArray(aP); gl.vertexAttribPointer(aP, 3, gl.FLOAT, false, 0, 0);
    gl.bindBuffer(gl.ARRAY_BUFFER, bNrm); gl.enableVertexAttribArray(aN); gl.vertexAttribPointer(aN, 3, gl.FLOAT, false, 0, 0);
    gl.bindBuffer(gl.ARRAY_BUFFER, bCol); gl.enableVertexAttribArray(aC); gl.vertexAttribPointer(aC, 3, gl.FLOAT, false, 0, 0);
    gl.drawArrays(gl.TRIANGLES, 0, nT * 3);

    // 3. Optional wireframe overlay
    if (showWire) {
      gl.useProgram(lineProg);
      gl.uniformMatrix4fv(gl.getUniformLocation(lineProg, "uMVP"), false, MVP);
      gl.uniform4f(gl.getUniformLocation(lineProg, "uColor"), 1.0, 1.0, 1.0, 0.16);
      const loc = gl.getAttribLocation(lineProg, "aPos");
      gl.bindBuffer(gl.ARRAY_BUFFER, bWire);
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, 3, gl.FLOAT, false, 0, 0);
      gl.drawArrays(gl.LINES, 0, nT * 6);
    }

    // 4. Optional translucent phone reference
    if (showPhone && bPhoneFill) {
      gl.depthMask(false);
      gl.useProgram(lineProg);
      gl.uniformMatrix4fv(gl.getUniformLocation(lineProg, "uMVP"), false, MVP);
      gl.uniform4f(gl.getUniformLocation(lineProg, "uColor"), 0.25, 0.72, 1.0, 0.20);
      const loc = gl.getAttribLocation(lineProg, "aPos");
      gl.bindBuffer(gl.ARRAY_BUFFER, bPhoneFill);
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, 3, gl.FLOAT, false, 0, 0);
      gl.drawArrays(gl.TRIANGLES, 0, nPhoneFill);

      gl.uniform4f(gl.getUniformLocation(lineProg, "uColor"), 0.45, 0.85, 1.0, 0.85);
      gl.bindBuffer(gl.ARRAY_BUFFER, bPhoneLine);
      gl.vertexAttribPointer(loc, 3, gl.FLOAT, false, 0, 0);
      gl.drawArrays(gl.LINES, 0, nPhoneLine);
      gl.depthMask(true);
    }

    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
})();
</script>
</body>
</html>
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("threemf", type=pathlib.Path)
    ap.add_argument("--plate", type=int, default=1)
    ap.add_argument("--out", type=pathlib.Path, required=True)
    ap.add_argument("--title", default="3D 模型交互预览")
    ap.add_argument("--subtitle", default="")
    ap.add_argument("--footer-left", default="")
    ap.add_argument("--footer-right", default="256 × 256 mm X2D 热床比例")
    ap.add_argument("--color", default=None, help="Override hex color e.g. #e6b333")
    ap.add_argument("--silk", action="store_true", help="Enable silk metallic sheen shader")
    ap.add_argument("--phone-ref", action="store_true", help="Add toggleable smartphone reference silhouette")
    ap.add_argument("--target-tris", type=int, default=20000)
    args = ap.parse_args()

    verts, tris, colours, plate_name = load_plate_mesh(args.threemf, args.plate, args.color)
    orig_t = len(tris)
    verts, tris = decimate_mesh(verts, tris, target_tris=args.target_tris)
    b64, meta = pack_mesh_b64(verts, tris, colours)

    # Ensure total HTML stays comfortably under Orca's 512 KB limit
    if len(b64) > 420_000:
        verts, tris = decimate_mesh(verts, tris, target_tris=int(args.target_tris * 0.5))
        b64, meta = pack_mesh_b64(verts, tris, colours)

    subtitle = args.subtitle or f"{meta['dx']} × {meta['dy']} × {meta['dz']} mm" + (f" · {plate_name}" if plate_name else "")
    swatch = args.color or (colours[meta["defaultSlot"]] if isinstance(colours[meta["defaultSlot"]], str) else "#d9a441")
    phone_btn = '<button class="btn" id="btnPhone">手机参考框</button>' if args.phone_ref else ""

    html = (
        HTML_TEMPLATE
        .replace("__TITLE__", escape(args.title))
        .replace("__SUBTITLE__", escape(subtitle))
        .replace("__FOOTER_LEFT__", escape(args.footer_left or f"源网格 {orig_t:,} 面 → 预览 {meta['nTris']:,} 面"))
        .replace("__FOOTER_RIGHT__", escape(args.footer_right))
        .replace("__PHONE_BTN__", phone_btn)
        .replace("__META_JSON__", json.dumps(meta))
        .replace("__DATA_B64__", b64)
        .replace("__IS_SILK__", "true" if args.silk else "false")
        .replace("__SHOW_PHONE__", "true" if args.phone_ref else "false")
        .replace("__SWATCH__", swatch)
    )
    if len(html.encode("utf-8")) >= 512 * 1024:
        ap.error("Preview too large; reduce --target-tris")
    if args.out.suffix != ".html":
        ap.error("Expected a new .html file")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x", encoding="utf-8") as out:
        out.write(html)
    print(f"Generated {args.out} ({args.out.stat().st_size:,} bytes, {orig_t:,} -> {meta['nTris']:,} tris)")


if __name__ == "__main__":
    main()
