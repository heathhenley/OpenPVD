"""Wall materials, window layout and roof photo coordinates."""

import csv
import hashlib
from functools import lru_cache
from pathlib import Path

import numpy as np
import shapely
from PIL import Image, ImageFilter
from scipy.spatial import cKDTree

from .acquire import fetch_many
from .geometry import Mesh
from .ground import projected_box

ROOF, WALL, BLANK = 0.0, 1.0, 2.0  # matches the viewer's shader
MATERIALS = ("brick", "wood", "stucco", "stone", "metal", "glass")
BAY_M, FLOOR_M, HOUSE_FLOOR_M, MIN_WINDOW_WALL_M = 2.7, 3.7, 3.0, 2.2
# Common paint colors on Providence houses, used where the photo does not show the walls.
HOUSE_PAINT = ("#e9e6dc", "#dcd3bd", "#c9ccc8", "#b9c4c9", "#b7bfa6", "#dccb9a", "#9aa5a6", "#c7b09a", "#8f5247", "#7f8f9b", "#efece4", "#a89f8f")
PHOTO_PX = 3280  # the photo's own resolution, 6 inches, for a 500 m tile
AERIAL_PX, LITE_PX, WIDE_PX = 2048, 1024, 4096
LEAN_STEP_PX, LEAN_PAD_M, COLOR_PAD_M = 2, 60.0, 120.0
WALL_SAMPLE_M2, SHADE_LIMIT, BRICK_SHARE, GLASS_MIN_M = 60.0, 48.0, 0.25, 25.0
LEAN_LIMIT, LEAN_STEP, LEAN_NEIGHBORHOOD_M = 0.36, 0.02, 110.0


def load_reviewed(path: Path) -> dict[str, dict]:
    with path.open(newline="") as f:
        rows = {r["id"]: r for r in csv.DictReader(f)}
    for r in rows.values():
        if r["material"] not in MATERIALS:
            raise ValueError(f"{r['id']}: unknown material {r['material']}")
    return rows


def is_house(height: float | None, footprint_area: float) -> bool:
    return (height or 0) < 14 and footprint_area < 330


def is_tank(outline) -> bool:
    """Round on plan, like the storage tanks along the harbor."""
    return outline.area > 90 and outline.area / (np.pi * shapely.minimum_bounding_radius(outline) ** 2) > 0.83


TANK = {"material": "metal", "tone": 0, "color": "#dcdcd6", "shops": False, "basis": "size", "source": None}


def facade_for(record: dict, footprint_area: float, color, reviewed: dict[str, dict], busy: bool = True) -> dict:
    """Wall look and where it came from: a photo review, the color in the aerial photo, or only the size.

    Storefronts are invented only on busy streets.
    """
    if r := reviewed.get(record["id"]):
        shops = r["shops"] == "yes"
        return {"material": r["material"], "tone": int(r["tone"]), "color": r["color"] or None, "shops": shops} | {
            "basis": "reviewed",
            "source": r["source"],
        }
    roll = int(hashlib.sha256(record["id"].encode()).hexdigest()[:8], 16)
    height = record["height_m"] or 0
    house = is_house(height, footprint_area)
    if color is not None and height < GLASS_MIN_M and (sum(color) / 3 < SHADE_LIMIT + 30 or color[2] > 1.04 * color[0]):
        color = None  # blue or dark on a low building means shade, not glass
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
    shops = busy and material != "wood" and height > 5 and not house
    paint = HOUSE_PAINT[(roll >> 12) % len(HOUSE_PAINT)] if house else None
    return {
        "material": material,
        "tone": tone,
        "color": paint if color is None else "#%02x%02x%02x" % tuple(int(v) for v in color),
        "shops": shops,
        "basis": basis,
        "source": None,
    }


def floor_height(height: float, house: bool = False) -> float:
    return height / max(1, round(height / (HOUSE_FLOOR_M if house else FLOOR_M)))


def texture_coordinates(mesh: Mesh, height: float, base: float, lean, house: bool = False, windows: bool = True) -> list[np.ndarray]:
    """uv: local X and Z in the photo for roofs, or (bay, floor) for walls. uv1: (top floor, kind).

    Bays are whole numbers across each wall, so windows never straddle a corner.
    mesh is in absolute elevation; lean is the photo's displacement per meter of height.
    """
    uv, info = np.zeros((len(mesh.positions), 2)), np.zeros((len(mesh.positions), 2))
    floor = floor_height(max(height, 2.0), house)
    order = np.argsort(mesh.face, kind="stable")
    for index in np.split(order, np.flatnonzero(np.diff(mesh.face[order])) + 1):
        p, n = mesh.positions[index], mesh.normals[index[0]]
        if n[1] > 0.3:
            rise = p[:, 1] - base
            uv[index] = p[:, [0, 2]] + np.outer(rise, lean)
            info[index] = (0, ROOF)
            continue
        along = p @ np.array([n[2], 0, -n[0]]) / max(np.hypot(n[0], n[2]), 1e-9)
        width, tall = np.ptp(along), np.ptp(p[:, 1])
        bays = max(1, round(width / BAY_M))
        uv[index, 0] = (along - along.min()) / max(width, 1e-6) * bays
        uv[index, 1] = (p[:, 1] - base) / floor
        plain = not windows or width < MIN_WINDOW_WALL_M or tall < 2.4 or n[1] < -0.3
        info[index] = ((p[:, 1].max() - base) / floor, BLANK if plain else WALL)
    return [uv, info]


# Aerial photo


class Aerial:
    """The aerial photo as one picture per city tile, read back in any rectangle."""

    def __init__(self, source: dict, origin, tiles: list[tuple[int, int]], tile_m: float, wide_extent):
        self.tile_m = tile_m
        self.pixel = tile_m / PHOTO_PX
        request = lambda name, box, size: (  # noqa: E731
            f"{source['id']}/{name}.jpg",
            source["url"],
            {
                "f": "image",
                "format": "jpg",
                "compressionQuality": 88,
                "bandIds": "0,1,2",
                "bbox": projected_box(origin, *box),
                "size": f"{size[0]},{size[1]}",
                "adjustAspectRatio": "false",
            },
            "image/jpeg",
        )
        boxes = [tuple(v * tile_m for v in (i, j, i + 1, j + 1)) for i, j in tiles]
        west, north, east, south = wide_extent
        wide_size = round(WIDE_PX * (east - west) / (south - north)), WIDE_PX
        jobs = [request(f"{i}_{j}", box, (PHOTO_PX, PHOTO_PX)) for (i, j), box in zip(tiles, boxes)]
        results = fetch_many([*jobs, request("wide", wide_extent, wide_size)])
        self.paths = {tile: path for tile, (path, _) in zip(tiles, results)}
        self.wide_path = results[-1][0]
        self.meta = [meta for _, meta in results]

    def crop(self, rectangle, shrink: int = 1, mode: str = "RGB") -> np.ndarray:
        """Pixels inside a rectangle, averaged by a whole factor. Black where no tile was read."""
        west, north, east, south = rectangle
        size = PHOTO_PX // shrink
        scale = size / self.tile_m
        c0, r0, c1, r1 = (round(v * scale) for v in rectangle)
        picture = Image.new(mode, (c1 - c0, r1 - r0))
        for (i, j), path in self.paths.items():
            if i * size < c1 and (i + 1) * size > c0 and j * size < r1 and (j + 1) * size > r0:
                picture.paste(read_photo(path, shrink, mode), (i * size - c0, j * size - r0))
        return np.asarray(picture)


@lru_cache(maxsize=3)  # about 32 MB each
def read_photo(path: Path, shrink: int, mode: str) -> Image.Image:
    image = Image.open(path)
    if image.size != (PHOTO_PX, PHOTO_PX):
        raise RuntimeError(f"aerial tile {path.name} is {image.size}")
    image = image.convert(mode)
    return image.resize((PHOTO_PX // shrink,) * 2, Image.BOX) if shrink > 1 else image


def write_aerial(image: Image.Image, output: Path) -> int:
    """The sharp and the light copy of one tile. Returns the bytes written."""
    total = 0
    for name, size in (("aerial", AERIAL_PX), ("aerial-lite", LITE_PX)):
        path = output / f"{name}.jpg"
        image.resize((size, size), Image.LANCZOS).save(path, quality=78, optimize=True, progressive=True)
        total += path.stat().st_size
    return total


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


TRIAL = np.arange(-LEAN_LIMIT, LEAN_LIMIT + 1e-9, LEAN_STEP)


def lean_scores(meshes: list[Mesh], gray: np.ndarray, west: float, north: float, pixel: float) -> np.ndarray:
    """For each building, how well its roof edges land on image edges at each trial lean."""
    gray = np.asarray(Image.fromarray(gray).filter(ImageFilter.GaussianBlur(1.2)), dtype=np.float32)
    gy, gx = np.gradient(gray)
    maps = np.zeros((len(meshes), len(TRIAL), len(TRIAL)), np.float32)
    for score, mesh in zip(maps, meshes):
        points, across = roof_edges(mesh)
        points, across = points[:: max(1, len(points) // 600)], across[:: max(1, len(across) // 600)]
        if len(points) <= 20:
            continue
        for r, kz in enumerate(TRIAL):
            x = (points[:, 0] + TRIAL[:, None] * points[:, 1] - west) / pixel
            z = (points[:, 2] + kz * points[:, 1] - north) / pixel
            i = np.clip(np.broadcast_to(z, x.shape).astype(int), 0, gray.shape[0] - 1)
            j = np.clip(x.astype(int), 0, gray.shape[1] - 1)
            score[r] = np.minimum(np.abs(gx[i, j] * across[:, 0] + gy[i, j] * across[:, 1]), 25).mean(axis=1)
        score[:] = (score - score.mean()) * np.sqrt(len(points))
    return maps


def photo_lean(maps: np.ndarray, centers: np.ndarray, wanted: np.ndarray) -> np.ndarray:
    """How far the photo shifts a roof per meter of height, as (east, south), for the wanted buildings.

    The photo is not a true orthophoto: roofs lean away from the camera. Nearby buildings share a camera
    position, so their scores are pooled.
    """
    tree = cKDTree(centers)
    lean = np.zeros((len(wanted), 2))
    for k, i in enumerate(wanted):
        near = tree.query_ball_point(centers[i], 3 * LEAN_NEIGHBORHOOD_M)
        weight = np.exp(-((centers[near] - centers[i]) ** 2).sum(axis=1) / (2 * LEAN_NEIGHBORHOOD_M**2))
        r, c = np.unravel_index(np.argmax(np.tensordot(weight.astype(np.float32), maps[near], axes=1)), maps.shape[1:])
        lean[k] = TRIAL[c], TRIAL[r]
    return lean


def wall_colors(meshes: list[Mesh], lean: np.ndarray, photo: np.ndarray, west: float, north: float, pixel: float) -> list:
    """Typical sunlit wall color of each building, where the leaning photo shows enough of its walls."""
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
        x = ((p[:, 0] + k[0] * p[:, 1] - west) / pixel).astype(int).clip(0, photo.shape[1] - 1)
        z = ((p[:, 2] + k[1] * p[:, 1] - north) / pixel).astype(int).clip(0, photo.shape[0] - 1)
        pixels = photo[z, x].astype(float)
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
