"""Terrain, bridge decks, street distances and the walkable grid, all in local meters."""

import json
from dataclasses import dataclass

import numpy as np
import shapely
from PIL import Image, ImageDraw, ImageFilter

from .acquire import fetch_cached
from .geometry import FT_US, Rings, polygons_of, ring_arrays

STEP_M = 2.0  # terrain grid
BLOCK_STEP_M = 1.0  # walking obstacles
STREET_STEP_M = 0.5  # distance to the curb
STREET_RANGE_M = 8.0
LAMP_SPACING_M, LAMP_REACH_M = 30.0, 13.0
MARKED_WIDTH_M = 6.0  # alleys and driveways get no markings
BANK_REACH_M = 3.0  # terrain this close to the shore slopes toward the river
WATER_DEPTH_M = 1.0
DECK_THICKNESS_M = 1.0
DECK_SIDEWALK_M = 2.5
MIN_BRIDGE_M = 6.0


@dataclass
class Grid:
    """Values at x0 + column * step, z0 + row * step. +Z is south, so rows run north to south."""

    x0: float
    z0: float
    step: float
    values: np.ndarray

    def sample(self, x, z) -> np.ndarray:
        rows, columns = self.values.shape
        c = np.clip((np.asarray(x) - self.x0) / self.step, 0, columns - 1.001)
        r = np.clip((np.asarray(z) - self.z0) / self.step, 0, rows - 1.001)
        i, j = r.astype(int), c.astype(int)
        v, fr, fc = self.values, r - i, c - j
        top = v[i, j] * (1 - fc) + v[i, j + 1] * fc
        return top * (1 - fr) + (v[i + 1, j] * (1 - fc) + v[i + 1, j + 1] * fc) * fr

    def points(self) -> tuple[np.ndarray, np.ndarray]:
        rows, columns = self.values.shape
        return np.meshgrid(self.x0 + np.arange(columns) * self.step, self.z0 + np.arange(rows) * self.step)


def projected_box(origin, west, north, east, south) -> str:
    x, y = origin
    return ",".join(f"{v:.4f}" for v in (x + west / FT_US, y - south / FT_US, x + east / FT_US, y - north / FT_US))


def load_terrain(source: dict, origin, ground) -> tuple[Grid, dict]:
    """Bare-earth NAVD88 meters, with pixel centers on the grid points."""
    west, north, east, south = ground
    columns, rows = round((east - west) / STEP_M) + 1, round((south - north) / STEP_M) + 1
    half = STEP_M / 2
    params = {
        "f": "image",
        "format": "tiff",
        "pixelType": "F32",
        "bbox": projected_box(origin, west - half, north - half, east + half, south + half),
        "bboxSR": 6568,
        "imageSR": 6568,
        "size": f"{columns},{rows}",
        "interpolation": "RSP_BilinearInterpolation",
        "adjustAspectRatio": "false",
    }
    path, meta = fetch_cached(f"{source['id']}/terrain.tif", source["url"], params, "image/tiff")
    values = np.asarray(Image.open(path), dtype=float)
    if values.shape != (rows, columns) or not np.isfinite(values).all() or np.abs(values).max() > 200:
        raise RuntimeError(f"unusable terrain raster {values.shape}")
    return Grid(west, north, STEP_M, values.copy()), meta


def cells_inside(grid: Grid, shape) -> np.ndarray:
    """Shapes use (X, -Z); grids use (X, Z)."""
    x, z = grid.points()
    return shapely.contains_xy(shape, x, -z)


def raise_banks(terrain: Grid, water) -> float:
    """Carry street level out over the water, in place, and return the water level.

    Providence's rivers run between vertical walls, which a 2 m grid would smear into slopes. The viewer
    cuts the ground at the exact shoreline instead, and bank_walls closes the gap.
    """
    level = float(np.median(terrain.values[cells_inside(terrain, water.buffer(-BANK_REACH_M))]))
    values, unknown = terrain.values, cells_inside(terrain, water.buffer(BANK_REACH_M))
    while unknown.any():
        total, count = np.zeros_like(values), np.zeros_like(values)
        for di, dj in ((0, 1), (0, -1), (1, 0), (-1, 0), (1, 1), (1, -1), (-1, 1), (-1, -1)):
            i, j = np.ogrid[: values.shape[0], : values.shape[1]]
            i, j = (i + di).clip(0, values.shape[0] - 1), (j + dj).clip(0, values.shape[1] - 1)
            known = ~unknown[i, j]
            total += np.where(known, values[i, j], 0)
            count += known
        reached = unknown & (count > 0)
        if not reached.any():
            raise RuntimeError("the scene is all water")
        values[reached] = total[reached] / count[reached]
        unknown &= ~reached
    return level


def bank_walls(water, terrain: Grid, level: float, ground) -> list[Rings]:
    """Walls facing the river from below the water up to the bank. The scene's own edge gets none."""
    west, north, east, south = ground
    edge = shapely.box(west, -south, east, -north).exterior.buffer(0.01)
    faces = []
    for polygon in polygons_of(water):
        for c in ring_arrays(shapely.geometry.polygon.orient(polygon.segmentize(4))):
            top = terrain.sample(c[:, 0], -c[:, 1])
            for a, b, ta, tb in zip(c[:-1], c[1:], top[:-1], top[1:]):
                if edge.covers(shapely.LineString([a, b])):
                    continue
                low = level - WATER_DEPTH_M
                p, q = [a[0], low, -a[1]], [b[0], low, -b[1]]
                r, s = [b[0], max(tb, level), -b[1]], [a[0], max(ta, level), -a[1]]
                # Water lies left of each edge, so this winding faces it. Triangles, because tops are not level.
                faces += [[np.array([q, p, s, q])], [np.array([q, s, r, q])]]
    return faces


def water_mask(water, ground) -> np.ndarray:
    """Share of each street-grid cell under water. The viewer cuts the ground where it passes half."""
    west, north, east, south = ground
    columns, rows = round((east - west) / STREET_STEP_M), round((south - north) / STREET_STEP_M)
    fine = 4
    image = Image.new("L", (columns * fine, rows * fine))
    draw = ImageDraw.Draw(image)
    scale = np.array([columns * fine / (east - west), rows * fine / (south - north)])
    for polygon in polygons_of(water):
        for ring, fill in ((polygon.exterior, 255), *((i, 0) for i in polygon.interiors)):
            points = (np.asarray(ring.coords)[:, :2] * [1, -1] - [west, north]) * scale
            draw.polygon([tuple(p) for p in points], fill=fill)
    # A slight blur turns the stepped edge into a smooth one at the halfway line.
    return np.asarray(image.resize((columns, rows), Image.BOX).filter(ImageFilter.GaussianBlur(1.2)))


def bridge_decks(roads: list[dict], water, terrain: Grid) -> list[dict]:
    """A flat-sided deck wherever a street crosses water, level between its two banks.

    Bare-earth terrain has no bridges, so without these a street would drop into the river.
    """
    decks = []
    banks = water.buffer(3)
    for road in roads:
        for line in shapely.get_parts(road["line"]):
            for part in shapely.get_parts(shapely.line_merge(shapely.intersection(line, banks))):
                if part.geom_type != "LineString" or part.length < MIN_BRIDGE_M:
                    continue
                points = np.array(part.segmentize(4).coords)[:, :2]
                along = np.r_[0, np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))]
                # Read each bank a little inland, clear of the sloping shore.
                ends = [points[0] + unit(points[0] - points[1]) * 6, points[-1] + unit(points[-1] - points[-2]) * 6]
                low, high = (float(terrain.sample(e[0], -e[1])) for e in ends)
                decks.append(
                    {
                        "name": road["name"],
                        "points": points,
                        "height": low + (high - low) * along / along[-1],
                        "half_width": road["width"] / 2 + (0 if road["footway"] else DECK_SIDEWALK_M),
                    }
                )
    return decks


def unit(v: np.ndarray) -> np.ndarray:
    return v / max(np.linalg.norm(v), 1e-9)


def deck_faces(deck: dict) -> list[Rings]:
    p, y = deck["points"], deck["height"]
    tangent = np.gradient(p, axis=0)
    tangent /= np.linalg.norm(tangent, axis=1, keepdims=True)
    side = np.column_stack([-tangent[:, 1], tangent[:, 0]]) * deck["half_width"]
    corner = lambda q, h: np.column_stack([q[:, 0], h, -q[:, 1]])  # noqa: E731
    left, right = corner(p + side, y), corner(p - side, y)
    drop = np.array([0, DECK_THICKNESS_M, 0])
    faces = []
    for i in range(len(p) - 1):
        a, b, c, d = right[i], right[i + 1], left[i + 1], left[i]
        for quad in ([a, b, c, d], [d - drop, c - drop, b - drop, a - drop], [a - drop, b - drop, b, a], [c - drop, d - drop, d, c]):
            # Two triangles, because a curving deck is not planar.
            faces += [[np.array([quad[0], quad[1], quad[2], quad[0]])], [np.array([quad[0], quad[2], quad[3], quad[0]])]]
    return faces


def walkable(terrain: Grid, decks: list[dict], buildings, water) -> tuple[Grid, np.ndarray]:
    """Height underfoot including decks, and a 1 m grid of cells a walker cannot enter."""
    walk = Grid(terrain.x0, terrain.z0, terrain.step, terrain.values.copy())
    x, z = walk.points()
    shapes = []
    for deck in decks:
        line = shapely.LineString(deck["points"])
        shapes.append(line.buffer(deck["half_width"], cap_style="flat"))
        # Two extra meters keep interpolation at the deck's edge from dipping toward the riverbed.
        inside = shapely.contains_xy(line.buffer(deck["half_width"] + 2, cap_style="square"), x, -z)
        distance = shapely.line_locate_point(line, shapely.points(x[inside], -z[inside]))
        along = np.r_[0, np.cumsum(np.linalg.norm(np.diff(deck["points"], axis=0), axis=1))]
        walk.values[inside] = np.maximum(walk.values[inside], np.interp(distance, along, deck["height"]))
    rows = int((terrain.values.shape[0] - 1) * terrain.step / BLOCK_STEP_M) + 1
    columns = int((terrain.values.shape[1] - 1) * terrain.step / BLOCK_STEP_M) + 1
    fine = Grid(terrain.x0, terrain.z0, BLOCK_STEP_M, np.zeros((rows, columns), bool))
    crossing = shapely.union_all(shapes).buffer(0.5) if shapes else shapely.Polygon()
    blocked = cells_inside(fine, buildings) | cells_inside(fine, shapely.difference(water, crossing))
    return walk, blocked


def street_grids(roads: list[dict], ground) -> tuple[np.ndarray, np.ndarray]:
    """Two pictures of the streets on a half-meter grid, as bytes.

    The first is meters from the nearest curb, negative on the roadway, over +-STREET_RANGE_M. The second
    lets the viewer paint markings: signed meters from the center line over the same range, meters to the
    curb of the nearest crossing street from 0 to STREET_RANGE_M, and whether traffic runs both ways.
    """
    west, north, east, south = ground
    columns, rows = round((east - west) / STREET_STEP_M), round((south - north) / STREET_STEP_M)
    far = lambda: np.full((rows, columns), STREET_RANGE_M, dtype=np.float32)  # noqa: E731
    curb, own, other, center, both = far(), far(), far(), far(), np.zeros((rows, columns), np.uint8)
    names = sorted({(r["name"] or "", r["width"]) for r in roads if not r["footway"]})
    # Pieces of one street meet end to end, so only a street with another name counts as crossing it.
    for name in dict.fromkeys(n for n, _ in names):
        street, middle, two_way = far(), far(), np.zeros((rows, columns), np.uint8)
        for road in roads:
            if road["footway"] or (road["name"] or "") != name:
                continue
            half = road["width"] / 2
            reach = half + STREET_RANGE_M
            for line in shapely.get_parts(road["line"]):
                c = np.array(line.coords)[:, :2] * [1, -1]
                for a, b in zip(c[:-1], c[1:]):
                    a, b = (a, b) if tuple(a) < tuple(b) else (b, a)  # keeps left and right consistent
                    lo, hi = np.minimum(a, b) - reach, np.maximum(a, b) + reach
                    j0, j1 = np.clip(((np.array([lo[0], hi[0]]) - west) / STREET_STEP_M).astype(int), 0, columns)
                    i0, i1 = np.clip(((np.array([lo[1], hi[1]]) - north) / STREET_STEP_M).astype(int), 0, rows)
                    if j0 >= j1 or i0 >= i1:
                        continue
                    x = west + (np.arange(j0, j1) + 0.5) * STREET_STEP_M - a[0]
                    z = (north + (np.arange(i0, i1) + 0.5) * STREET_STEP_M)[:, None] - a[1]
                    d = b - a
                    length = max(np.hypot(*d), 1e-6)
                    t = np.clip((x * d[0] + z * d[1]) / length**2, 0, 1)
                    distance = np.hypot(x - t * d[0], z - t * d[1]) - half
                    view = np.s_[i0:i1, j0:j1]
                    closer = distance < street[view]
                    street[view][closer] = distance[closer]
                    middle[view][closer] = np.broadcast_to((x * d[1] - z * d[0]) / length, closer.shape)[closer]
                    two_way[view][closer] = 255 * road["two_way"]
        np.minimum(curb, street, out=curb)
        if max(w for n, w in names if n == name) < MARKED_WIDTH_M:
            continue
        first = street < own
        other = np.where(first, own, np.minimum(other, street))
        own, center, both = np.where(first, street, own), np.where(first, middle, center), np.where(first, two_way, both)
    span = lambda v, low, high: np.clip(np.rint((v - low) / (high - low) * 255), 0, 255).astype(np.uint8)  # noqa: E731
    r = STREET_RANGE_M
    return span(curb, -r, r), np.dstack([span(center, -r, r), span(other, 0, r), both])


def place_lamps(roads: list[dict], curb: np.ndarray, blocked: np.ndarray, ground) -> tuple[list, np.ndarray]:
    """Invented street lamps on alternating sidewalks, and the light they pool on the ground as bytes."""
    west, north, *_ = ground
    lamps, glow = [], np.zeros(curb.shape, np.float32)
    reach = int(LAMP_REACH_M / STREET_STEP_M)
    y, x = np.mgrid[-reach : reach + 1, -reach : reach + 1] * STREET_STEP_M / LAMP_REACH_M
    pool = np.clip(1 - np.hypot(x, y), 0, 1) ** 1.6
    for road in roads:
        if road["footway"] or road["width"] < MARKED_WIDTH_M:
            continue
        for line in shapely.get_parts(road["line"]):
            for k in range(int(line.length / LAMP_SPACING_M + 0.5)):
                at = (k + 0.5) * LAMP_SPACING_M
                p, q = (np.array(line.interpolate(min(at + e, line.length)).coords[0][:2]) * [1, -1] for e in (0, 0.5))
                side = np.array([-(q - p)[1], (q - p)[0]]) / max(np.hypot(*(q - p)), 1e-6)
                spot = p + side * (road["width"] / 2 + 0.7) * (1 if k % 2 else -1)
                i, j = round((spot[1] - north) / BLOCK_STEP_M), round((spot[0] - west) / BLOCK_STEP_M)
                r, c = int((spot[1] - north) / STREET_STEP_M), int((spot[0] - west) / STREET_STEP_M)
                if not (reach < r < curb.shape[0] - reach - 1 and reach < c < curb.shape[1] - reach - 1):
                    continue
                # 128 is the curb itself, so a lower value would put the lamp in some other street.
                if blocked[i, j] or curb[r, c] < 132:
                    continue
                lamps.append([round(float(v), 2) for v in spot])
                view = glow[r - reach : r + reach + 1, c - reach : c + reach + 1]
                np.maximum(view, pool, out=view)
    return lamps, np.rint(glow * 255).astype(np.uint8)


def load_trees(source: dict, box_wgs84, to_local, blocked: np.ndarray, ground) -> tuple[dict, dict]:
    """Street trees as [x, z, trunk diameter in inches, species index], away from buildings and water."""
    west, south, east, north = box_wgs84
    params = {
        "$where": f"within_box(the_geom,{north:.6f},{west:.6f},{south:.6f},{east:.6f})",
        "$select": "the_geom,spp,dbh",
        "$order": ":id",
        "$limit": 20000,
    }
    path, meta = fetch_cached(f"{source['id']}/trees.json", source["url"], params, "json")
    rows = json.loads(path.read_text())
    species = sorted({r.get("spp") or "Unknown" for r in rows})
    trees, dropped = [], 0
    for r in rows:
        x, y = to_local(*r["the_geom"]["coordinates"])
        i, j = round((-y - ground[1]) / BLOCK_STEP_M), round((x - ground[0]) / BLOCK_STEP_M)
        if not (0 <= i < blocked.shape[0] and 0 <= j < blocked.shape[1]) or blocked[i, j]:
            dropped += 1
            continue
        trees.append([round(x, 2), round(-y, 2), float(r.get("dbh") or 6), species.index(r.get("spp") or "Unknown")])
    return {"species": species, "trees": trees}, {**meta, "read": len(rows), "used": len(trees), "dropped": dropped}


def skirt(outline, base: float, terrain: Grid) -> list[Rings]:
    """Walls from the base plane down to the ground, where the terrain falls below a building's base."""
    faces = []
    for polygon in polygons_of(outline):
        for c in ring_arrays(shapely.geometry.polygon.orient(polygon)):
            low = terrain.sample(c[:, 0], -c[:, 1]) - 0.3
            for (a, la), (b, lb) in zip(zip(c[:-1], low[:-1]), zip(c[1:], low[1:])):
                if min(la, lb) < base - 0.35:
                    bottom = min(la, lb)
                    faces.append(
                        [np.array([[a[0], bottom, -a[1]], [b[0], bottom, -b[1]], [b[0], base, -b[1]], [a[0], base, -a[1]], [a[0], bottom, -a[1]]])]
                    )
    return faces
