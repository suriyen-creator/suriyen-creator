#!/usr/bin/env python3
"""Trace the Dobot Magician meshes into flat vector parts for the heatmap card.

One-off tool: only needed to regenerate scripts/magician.json. The card generator itself stays stdlib only.

    git clone --depth 1 https://github.com/jkaniuka/magician_ros2
    uv run --with numpy --with trimesh --with pycollada --with networkx --with opencv-python-headless \
        tools/trace_magician.py magician_ros2/dobot_description

J2 and J3 both turn about the robot's Y axis. Seen along Y, every link is therefore a rigid 2D shape and its
side view stays exact at any pose. Coordinates are millimetres, y down, reach to the left, origin at the
link's own joint; link poses are taken at J2 = J3 = 0 (rear arm upright, forearm level).
"""

import json
import math
import sys
from pathlib import Path

import cv2
import numpy as np
import trimesh

L2, L3 = 0.135, 0.147  # URDF link lengths, metres
OFF2, OFF3 = math.radians(20), math.radians(7)  # pose the meshes were exported in
EX = L2 * math.sin(OFF2) + L3 * math.cos(OFF2 + OFF3)
EZ = L2 - (L2 * math.cos(OFF2) + L3 * math.sin(OFF2 + OFF3))
RES = 8000  # raster resolution, px per metre
LIGHT = np.array([0.35, 0.75, 0.55])
# part name: (mesh, pitch, origin) as in magician.urdf.xacro
PARTS = {
    "base": ("magicianBase", 0, (0, 0)),
    "turret": ("magicianLink1", 0, (0, 0)),
    "rear": ("magicianLink2", -OFF2, (0, 0)),
    "fore": ("magicianLink3", -OFF2 - OFF3, (L2 * math.sin(OFF3), -L2 * math.cos(OFF3))),
    "wrist": ("magicianLink4", 0, (-EX, EZ)),
    "tool": ("suction_cup", 0, (0.23707 - EX, EZ + 0.0467517)),
}


def material(color: np.ndarray) -> str:
    if color[1] > color[0] + 0.2:
        return "led"
    return "shell" if color.mean() > 0.7 else "metal" if color.mean() > 0.3 else "plate"


def load(path: Path) -> list:
    scene, out = trimesh.load(path), []
    for node in scene.graph.nodes_geometry:
        matrix, name = scene.graph[node]
        mesh = scene.geometry[name]
        color = np.array(mesh.visual.material.main_color[:3], float) / 255
        out.append((trimesh.transform_points(mesh.vertices, matrix)[mesh.faces], material(color)))
    return out


def raster(groups: list) -> tuple:
    """Z-buffered orthographic view from +Y: per-pixel material index and brightness."""
    names = ["", "shell", "plate", "metal", "led"]
    allv = np.concatenate([tri.reshape(-1, 3) for tri, _ in groups])
    x1, z1 = allv[:, 0].max() + 0.002, allv[:, 2].max() + 0.002
    w = int((x1 - allv[:, 0].min() + 0.002) * RES)
    h = int((z1 - allv[:, 2].min() + 0.002) * RES)
    depth, mat, lum = np.full((h, w), -9.0), np.zeros((h, w), np.uint8), np.zeros((h, w))
    for tri, name in groups:
        for t in tri:
            n = np.cross(t[1] - t[0], t[2] - t[0])
            size = np.linalg.norm(n)
            u, v = (x1 - t[:, 0]) * RES, (z1 - t[:, 2]) * RES
            den = (v[1] - v[2]) * (u[0] - u[2]) + (u[2] - u[1]) * (v[0] - v[2])
            if size < 1e-14 or abs(den) < 1e-9:
                continue
            a, b = max(0, math.floor(u.min())), min(w, math.ceil(u.max()) + 1)
            c, d = max(0, math.floor(v.min())), min(h, math.ceil(v.max()) + 1)
            px, py = np.meshgrid(np.arange(a, b) + 0.5, np.arange(c, d) + 0.5)
            p = ((v[1] - v[2]) * (px - u[2]) + (u[2] - u[1]) * (py - v[2])) / den
            q = ((v[2] - v[0]) * (px - u[2]) + (u[0] - u[2]) * (py - v[2])) / den
            y = p * t[0, 1] + q * t[1, 1] + (1 - p - q) * t[2, 1]
            hit = (p >= -1e-6) & (q >= -1e-6) & (p + q <= 1 + 1e-6) & (y > depth[c:d, a:b])
            depth[c:d, a:b][hit] = y[hit]
            mat[c:d, a:b][hit] = names.index(name)
            lum[c:d, a:b][hit] = float((n if n[1] >= 0 else -n) @ LIGHT / size)
    return names, mat, lum, x1, z1


def trace(mask: np.ndarray, x1: float, z1: float, min_area: float = 1.0) -> str:
    """Even-odd SVG path of a mask, simplified to 0.12 mm; specks under `min_area` mm2 are dropped."""
    k = np.ones((9, 9), np.uint8)  # about 1 mm: heals z-fighting between coplanar faces
    mask = cv2.morphologyEx(cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_CLOSE, k), cv2.MORPH_OPEN, k)
    mm, path = 1000 / RES, []
    for c in cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)[0]:
        if cv2.contourArea(c) * mm * mm < min_area:
            continue
        pts = cv2.approxPolyDP(c, 0.12 / mm, True)[:, 0]
        path.append("M" + "L".join(f"{(x + .5) * mm - x1 * 1000:.1f} {(y + .5) * mm - z1 * 1000:.1f}" for x, y in pts) + "Z")
    return "".join(path)


def main() -> None:
    root = Path(sys.argv[1]) / "meshes" / "dae"
    parts = {}
    for part, (mesh, pitch, (ox, oz)) in PARTS.items():
        c, s = math.cos(pitch), math.sin(pitch)
        rot = np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])
        groups = [(tri @ rot.T + np.array([ox, 0, oz]), m) for tri, m in load(root / f"{mesh}.dae")]
        names, mat, lum, x1, z1 = raster(groups)
        layers = [["edge", 0, trace(mat > 0, x1, z1)]]
        for i, name in enumerate(names[1:], 1):
            for shade, limit in enumerate((-9, 0.62, 0.8, 0.93)):
                path = trace((mat == i) & (lum >= limit), x1, z1)
                if path and (not layers or layers[-1][2] != path or layers[-1][0] != name):
                    layers.append([name, shade, path])
                elif path:
                    layers[-1][1] = shade  # same outline, brighter shade wins
        parts[part] = layers
        pts = np.concatenate([tri.reshape(-1, 3) for tri, _ in groups]) * 1000
        print(part, "x", pts[:, 0].min().round(1), pts[:, 0].max().round(1), "z", pts[:, 2].min().round(1), pts[:, 2].max().round(1), sum(len(l[2]) for l in layers))
        if part == "fore":
            ear = pts[pts[:, 0] < pts[:, 0].min() + 3]
            print("  rear ear z", ear[:, 2].min().round(1), ear[:, 2].max().round(1))
    out = Path(__file__).resolve().parent.parent / "scripts" / "magician.json"
    out.write_text(json.dumps({
        "source": "Side view traced from https://github.com/jkaniuka/magician_ros2 (dobot_description)",
        "license": " ".join((Path(sys.argv[1]).resolve().parent / "LICENSE").read_text().split()),
        "parts": parts,
    }, indent=1) + "\n")


if __name__ == "__main__":
    main()
