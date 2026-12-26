"""Wall materials, window layout and roof photo coordinates."""

import csv
import hashlib
import io
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from .acquire import fetch_cached
from .geometry import Mesh
from .ground import projected_box

ROOF, WALL, BLANK = 0.0, 1.0, 2.0  # matches the viewer's shader
MATERIALS = ("brick", "wood", "stucco", "stone", "metal", "glass")
BAY_M, FLOOR_M, MIN_WINDOW_WALL_M = 2.7, 3.7, 2.2
TILES, TILE_PX, LITE_PX = 2, 4096, 2048
WALL_SAMPLE_M2, SHADE_LIMIT, BRICK_SHARE = 60.0, 48.0, 0.25
LEAN_LIMIT, LEAN_STEP, LEAN_NEIGHBORHOOD_M = 0.36, 0.02, 110.0


def load_reviewed(path: Path) -> dict[str, dict]:
    with path.open(newline="") as f:
        rows = {r["id"]: r for r in csv.DictReader(f)}
    for r in rows.values():
        if r["material"] not in MATERIALS:
            raise ValueError(f"{r['id']}: unknown material {r['material']}")
    return rows


def facade_for(record: dict, footprint_area: float, color, reviewed: dict[str, dict]) -> dict:
    """Wall look and where it came from: a photo review, the color in the aerial photo, or only the size."""
    if r := reviewed.get(record["id"]):
        shops = r["shops"] == "yes"
        return {"material": r["material"], "tone": int(r["tone"]), "color": r["color"] or None, "shops": shops} | {
            "basis": "reviewed",
            "source": r["source"],
        }
    roll = int(hashlib.sha256(record["id"].encode()).hexdigest()[:8], 16)
    height = record["height_m"] or 0
    house = height < 14 and footprint_area < 330
    basis = "aerial" if color is not None else "size"
    if color is None:
        material = "wood" if house else ("brick", "brick", "stone", "stucco")[roll % 4]
        tone = (roll >> 8) % 3
    else:
        red, green, blue = (float(v) for v in color)
        bright = (red + green + blue) / 3
        if red > 1.16 * green and red > 1.24 * blue:
            material, tone = "brick", 0 if bright < 125 else 2
        elif bright < 78 or blue > 1.08 * red:
            material, tone = "glass", 1 if bright < 78 else 0
        elif house:
            material, tone = "wood", roll % 2
        else:
            material, tone = "stone" if roll % 3 else "stucco", 0
    shops = material != "wood" and height > 5 and not house
    return {
        "material": material,
        "tone": tone,
        "color": None if color is None else "#%02x%02x%02x" % tuple(int(v) for v in color),
        "shops": shops,
        "basis": basis,
        "source": None,
    }


def floor_height(height: float) -> float:
    return height / max(1, round(height / FLOOR_M))


def texture_coordinates(mesh: Mesh, height: float, base: float, lean, ground) -> list[np.ndarray]:
    """uv: photo position for roofs, or (bay, floor) for walls. uv1: (top floor, kind).

    Bays are whole numbers across each wall, so windows never straddle a corner.
    mesh is in absolute elevation; lean is the photo's displacement per meter of height.
    """
    west, north, east, south = ground
    uv, info = np.zeros((len(mesh.positions), 2)), np.zeros((len(mesh.positions), 2))
    floor = floor_height(max(height, 2.0))
    order = np.argsort(mesh.face, kind="stable")
    for index in np.split(order, np.flatnonzero(np.diff(mesh.face[order])) + 1):
        p, n = mesh.positions[index], mesh.normals[index[0]]
        if n[1] > 0.3:
            rise = p[:, 1] - base
            uv[index, 0] = (p[:, 0] + lean[0] * rise - west) / (east - west)
            uv[index, 1] = (p[:, 2] + lean[1] * rise - north) / (south - north)
            info[index] = (0, ROOF)
            continue
        along = p @ np.array([n[2], 0, -n[0]]) / max(np.hypot(n[0], n[2]), 1e-9)
        width, tall = np.ptp(along), np.ptp(p[:, 1])
        bays = max(1, round(width / BAY_M))
        uv[index, 0] = (along - along.min()) / max(width, 1e-6) * bays
        uv[index, 1] = (p[:, 1] - base) / floor
        plain = width < MIN_WINDOW_WALL_M or tall < 2.4 or n[1] < -0.3
        info[index] = ((p[:, 1].max() - base) / floor, BLANK if plain else WALL)
    return [uv, info]


# Aerial photo


def load_aerial(source: dict, origin, ground) -> tuple[list[Image.Image], list[dict]]:
    """Four tiles, west to east then north to south."""
    west, north, east, south = ground
    dx, dz = (east - west) / TILES, (south - north) / TILES
    images, metas = [], []
    for row in range(TILES):
        for column in range(TILES):
            w, n = west + column * dx, north + row * dz
            params = {
                "f": "image",
                "format": "jpg",
                "compressionQuality": 88,
                "bandIds": "0,1,2",
                "bbox": projected_box(origin, w, n, w + dx, n + dz),
                "size": f"{TILE_PX},{TILE_PX}",
                "adjustAspectRatio": "false",
            }
            path, meta = fetch_cached(f"{source['id']}/tile-{row}{column}.jpg", source["url"], params, "image/jpeg")
            image = Image.open(io.BytesIO(path.read_bytes())).convert("RGB")
            if image.size != (TILE_PX, TILE_PX):
                raise RuntimeError(f"aerial tile is {image.size}")
            images.append(image)
            metas.append(meta)
    return images, metas


def write_aerial(images: list[Image.Image], output: Path) -> dict[str, int]:
    sizes = {}
    for i, image in enumerate(images):
        for name, picture in (("aerial", image), ("aerial-lite", image.resize((LITE_PX, LITE_PX), Image.LANCZOS))):
            path = output / f"{name}-{i}.jpg"
            picture.save(path, quality=78, optimize=True, progressive=True)
            sizes[path.name] = path.stat().st_size
    return sizes


def roof_edges(mesh: Mesh) -> tuple[np.ndarray, np.ndarray]:
    """Points about a meter apart along roof edges, with the horizontal direction across each edge."""
    tris = mesh.indices[mesh.normals[mesh.indices[:, 0], 1] > 0.6]
    edges = np.sort(np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]]), axis=1)
    edges, count = np.unique(edges, axis=0, return_counts=True)
    a, b = mesh.positions[edges[count == 1, 0]], mesh.positions[edges[count == 1, 1]]
    points, across = [], []
    for p, q in zip(a, b):
        length = np.hypot(*(q - p)[[0, 2]])
        if length < 3:
            continue
        t = (np.arange(int(length)) + 0.5)[:, None] / int(length)
        points.append(p + (q - p) * t)
        across.append(np.tile([(q - p)[2] / length, -(q - p)[0] / length], (len(t), 1)))
    if not points:
        return np.empty((0, 3)), np.empty((0, 2))
    return np.concatenate(points), np.concatenate(across)


def photo_lean(meshes: list[Mesh], images: list[Image.Image], ground) -> np.ndarray:
    """How far the photo shifts a roof per meter of height, for each building, as (east, south).

    The photo is not a true orthophoto: roofs lean away from the camera. For each trial lean, score how
    well roof edges land on image edges, then pool nearby buildings, which share a camera position.
    """
    west, north, east, south = ground
    small = Image.new("L", (LITE_PX * TILES, LITE_PX * TILES))
    for i, image in enumerate(images):
        small.paste(image.convert("L").resize((LITE_PX, LITE_PX), Image.BOX), (i % TILES * LITE_PX, i // TILES * LITE_PX))
    gray = np.asarray(small.filter(ImageFilter.GaussianBlur(1.2)), dtype=np.float32)
    gy, gx = np.gradient(gray)
    scale = np.array([gray.shape[1] / (east - west), gray.shape[0] / (south - north)])
    trial = np.arange(-LEAN_LIMIT, LEAN_LIMIT + 1e-9, LEAN_STEP)
    maps, centers = [], []
    for mesh in meshes:
        centers.append(mesh.positions[:, [0, 2]].mean(axis=0))
        points, across = roof_edges(mesh)
        points, across = points[:: max(1, len(points) // 600)], across[:: max(1, len(across) // 600)]
        score = np.zeros((len(trial), len(trial)))
        if len(points) > 20:
            for r, kz in enumerate(trial):
                x = (points[:, 0] + trial[:, None] * points[:, 1] - west) * scale[0]
                z = (points[:, 2] + kz * points[:, 1] - north) * scale[1]
                i = np.clip(np.broadcast_to(z, x.shape).astype(int), 0, gray.shape[0] - 1)
                j = np.clip(x.astype(int), 0, gray.shape[1] - 1)
                score[r] = np.minimum(np.abs(gx[i, j] * across[:, 0] + gy[i, j] * across[:, 1]), 25).mean(axis=1)
            score = (score - score.mean()) * np.sqrt(len(points))
        maps.append(score)
    maps, centers = np.array(maps), np.array(centers)
    lean = np.zeros((len(meshes), 2))
    for i, center in enumerate(centers):
        weight = np.exp(-(((centers - center) ** 2).sum(axis=1)) / (2 * LEAN_NEIGHBORHOOD_M**2))
        r, c = np.unravel_index(np.argmax(np.tensordot(weight, maps, axes=1)), maps.shape[1:])
        lean[i] = trial[c], trial[r]
    return lean


def wall_colors(meshes: list[Mesh], lean: np.ndarray, images: list[Image.Image], ground) -> list:
    """Typical sunlit wall color of each building, where the leaning photo shows enough of its walls."""
    west, north, east, south = ground
    full = np.concatenate([np.concatenate([np.asarray(i) for i in images[r * TILES :][:TILES]], 1) for r in range(TILES)])
    scale = np.array([full.shape[1] / (east - west), full.shape[0] / (south - north)])
    colors = []
    for mesh, k in zip(meshes, lean):
        tris = mesh.positions[mesh.indices]
        normal = mesh.normals[mesh.indices[:, 0]]
        # The roof shifts toward k, so walls facing the other way are in view. Skip those seen edge-on.
        seen = (np.abs(normal[:, 1]) < 0.2) & (normal[:, [0, 2]] @ k < -0.6 * np.hypot(*k)) & (np.hypot(*k) > 0.06)
        tris = tris[seen]
        area = np.linalg.norm(np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]), axis=1) / 2
        if area.sum() < WALL_SAMPLE_M2:
            colors.append(None)
            continue
        rng = np.random.default_rng(0)
        pick = rng.choice(len(tris), 4000, p=area / area.sum())
        a, b = np.sort(rng.random((2, 4000)), axis=0)
        p = tris[pick, 0] * a[:, None] + tris[pick, 1] * (b - a)[:, None] + tris[pick, 2] * (1 - b)[:, None]
        # Street trees, cars and neighbors hide the lowest part.
        p = p[p[:, 1] > min(5, mesh.positions[:, 1].max() * 0.35)]
        x = ((p[:, 0] + k[0] * p[:, 1] - west) * scale[0]).astype(int).clip(0, full.shape[1] - 1)
        z = ((p[:, 2] + k[1] * p[:, 1] - north) * scale[1]).astype(int).clip(0, full.shape[0] - 1)
        pixels = full[z, x].astype(float)
        if len(pixels) < 300:
            colors.append(None)
            continue
        # Windows and shade are darker than the wall between them; glare is brighter.
        light = pixels.mean(axis=1)
        low, high = np.percentile(light, [55, 85])
        color = np.median(pixels[(light >= low) & (light <= high)], axis=0)
        # White trim outshines brick, so brick is recognized by its share of the wall.
        red = pixels[(light > 55) & (pixels[:, 0] > 1.16 * pixels[:, 1]) & (pixels[:, 0] > 1.24 * pixels[:, 2])]
        if len(red) > BRICK_SHARE * (light > 55).sum():
            color = np.median(red, axis=0)
        colors.append(color if color.mean() > SHADE_LIMIT else None)
    return colors
