"""Terrain, water, bridge decks, street distances and the walkable grid, all in local meters.

A rectangle is (west, north, east, south) in X and Z. The street, lamp and walking grids cover one tile at a
time, with PAD_M more on each side so that nothing changes at a tile's edge.
"""

from dataclasses import dataclass

import numpy as np
import shapely
from PIL import Image, ImageDraw, ImageFilter
from scipy import ndimage

from .acquire import fetch_many
from .geometry import FT_US, Rings, polygons_of, ring_arrays
from .lidar import CELL_M, NONE

STEP_M = 2.0  # terrain grid
BLOCK_STEP_M = 1.0  # walking obstacles
STREET_STEP_M = 0.5  # distance to the curb
STREET_RANGE_M = 8.0
PAD_M = 32.0
CURB_M = 0.5
SIDEWALK_M = 4.6  # as drawn by the viewer; the curb distance is stretched where a sidewalk is narrower
TRUNK_CURB = 139  # in the curb picture, 0.7 m outside the curb
LAMP_SPACING_M, LAMP_REACH_M = 30.0, 13.0
MARKED_WIDTH_M = 6.0  # alleys and driveways get no markings
TERRAIN_BLOCK = 1000  # points per side of one download
WIDE_STEP_M = 25.0  # terrain of the whole city and its surroundings
BANK_REACH_M = 3.0  # terrain this close to the shore slopes toward the river
BANK_STEPS = 8  # terrain cells carried out over the water
TIDAL_M = 1.0  # water below this level is the bay and its rivers, which run between walls
WATER_DEPTH_M = 1.0
DECK_THICKNESS_M, PARAPET_M = 1.2, 0.9
DECK_PIECE_M = 12.0
MIN_DECK_M2 = 40.0
GRADE_BESIDE_M, GRADE_CELLS = 3.0, 2.5
UNDER_DECK_M = 2.5  # more room than this below a deck means a road or path can pass
UNDER_DECK = 40  # in the water picture, too low to count as water


@dataclass
class Water:
    outline: object  # one polygon in local (X, -Z)
    level: float
    tidal: bool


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

    def crop(self, rectangle) -> "Grid":
        """The part inside a rectangle whose sides lie on grid lines. Shares memory with this grid."""
        west, north, east, south = rectangle
        c0, r0 = round((west - self.x0) / self.step), round((north - self.z0) / self.step)
        c1, r1 = round((east - self.x0) / self.step), round((south - self.z0) / self.step)
        rows, columns = self.values.shape
        c0, r0, c1, r1 = max(c0, 0), max(r0, 0), min(c1, columns - 1), min(r1, rows - 1)
        return Grid(self.x0 + c0 * self.step, self.z0 + r0 * self.step, self.step, self.values[r0 : r1 + 1, c0 : c1 + 1])

    def around(self, outline, pad: float) -> "Grid":
        """The part around a shape given in local (X, -Z)."""
        x0, y0, x1, y1 = outline.bounds
        west, north, east, south = x0 - pad, -y1 - pad, x1 + pad, -y0 + pad
        snap = lambda v, origin, side: origin + side((v - origin) / self.step) * self.step  # noqa: E731
        return self.crop((snap(west, self.x0, np.floor), snap(north, self.z0, np.floor), snap(east, self.x0, np.ceil), snap(south, self.z0, np.ceil)))

    @property
    def extent(self) -> tuple[float, float, float, float]:
        rows, columns = self.values.shape
        return self.x0, self.z0, self.x0 + (columns - 1) * self.step, self.z0 + (rows - 1) * self.step


def projected_box(origin, west, north, east, south) -> str:
    x, y = origin
    return ",".join(f"{v:.4f}" for v in (x + west / FT_US, y - south / FT_US, x + east / FT_US, y - north / FT_US))


def terrain_request(source: dict, name: str, origin, west: float, north: float, columns: int, rows: int, step: float):
    """Bare-earth NAVD88 meters, with pixel centers on the grid points."""
    half = step / 2
    box = (west - half, north - half, west + (columns - 0.5) * step, north + (rows - 0.5) * step)
    params = {
        "f": "image",
        "format": "tiff",
        "pixelType": "F32",
        "compression": "LZW",  # the default leaves out blocks of flat water
        "bbox": projected_box(origin, *box),
        "bboxSR": 6568,
        "imageSR": 6568,
        "size": f"{columns},{rows}",
        "interpolation": "RSP_BilinearInterpolation",
        "adjustAspectRatio": "false",
    }
    return f"{source['id']}/{name}.tif", source["url"], params, "image/tiff"


def read_terrain(path, shape) -> np.ndarray:
    values = np.asarray(Image.open(path), dtype=np.float32)
    if values.shape != shape or not np.isfinite(values).all() or np.abs(values).max() > 300:
        raise RuntimeError(f"unusable terrain raster {path.name} {values.shape}")
    return values


def load_terrain(source: dict, origin, extent, wide_extent) -> tuple[Grid, Grid, list[dict]]:
    """The city on a fine grid, and the city with its surroundings on a coarse one."""
    west, north, east, south = extent
    columns, rows = round((east - west) / STEP_M) + 1, round((south - north) / STEP_M) + 1
    blocks = [
        (r, c, min(TERRAIN_BLOCK, rows - r), min(TERRAIN_BLOCK, columns - c))
        for r in range(0, rows, TERRAIN_BLOCK)
        for c in range(0, columns, TERRAIN_BLOCK)
    ]
    jobs = [
        terrain_request(source, f"{r}-{c}", origin, west + c * STEP_M, north + r * STEP_M, width, height, STEP_M)
        for r, c, height, width in blocks
    ]
    x, z = wide_extent[:2]
    size = [round((wide_extent[i + 2] - wide_extent[i]) / WIDE_STEP_M) + 1 for i in (0, 1)]
    results = fetch_many([*jobs, terrain_request(source, "wide", origin, x, z, *size, WIDE_STEP_M)])
    values = np.empty((rows, columns), np.float32)
    for (r, c, height, width), (path, _) in zip(blocks, results):
        values[r : r + height, c : c + width] = read_terrain(path, (height, width))
    wide = read_terrain(results[-1][0], (size[1], size[0])).copy()
    return Grid(west, north, STEP_M, values), Grid(x, z, WIDE_STEP_M, wide), [meta for _, meta in results]


def cells_inside(grid: Grid, shape) -> np.ndarray:
    """Shapes use (X, -Z); grids use (X, Z)."""
    x, z = grid.points()
    return shapely.contains_xy(shape, x, -z)


def water_bodies(water, terrain: Grid, wide: Grid) -> list[Water]:
    """Each stretch of water with its own level, because ponds lie far above the bay."""
    west, north, east, south = terrain.extent
    fine = shapely.box(west, -south, east, -north)
    bodies = []
    for polygon in polygons_of(water):
        grid = terrain if polygon.intersection(fine).area > 0.5 * polygon.area else wide
        near = grid.around(polygon, 0)
        inner = polygon.buffer(-BANK_REACH_M)
        found = near.values[cells_inside(near, inner)] if not inner.is_empty else np.empty(0)
        if not len(found):
            point = polygon.representative_point()
            found = grid.sample(point.x, -point.y)
        level = float(np.median(found))
        bodies.append(Water(polygon, level, level < TIDAL_M))
    return bodies


def raise_banks(terrain: Grid, water) -> None:
    """Carry street level a little way out over the water, in place.

    Providence's tidal rivers run between vertical walls, which a 2 m grid would smear into slopes. The
    viewer cuts the ground at the exact shoreline instead, and bank_walls closes the gap.
    """
    values, unknown = terrain.values, cells_inside(terrain, water.buffer(BANK_REACH_M))
    for _ in range(BANK_STEPS):
        total, count = np.zeros_like(values), np.zeros_like(values)
        for di, dj in ((0, 1), (0, -1), (1, 0), (-1, 0), (1, 1), (1, -1), (-1, 1), (-1, -1)):
            i, j = np.ogrid[: values.shape[0], : values.shape[1]]
            i, j = (i + di).clip(0, values.shape[0] - 1), (j + dj).clip(0, values.shape[1] - 1)
            known = ~unknown[i, j]
            total += np.where(known, values[i, j], 0)
            count += known
        reached = unknown & (count > 0)
        values[reached] = total[reached] / count[reached]
        unknown &= ~reached


def bank_walls(water, terrain: Grid, level: float) -> list[Rings]:
    """Walls facing the water from below its surface up to the bank. The terrain's own edge gets none."""
    west, north, east, south = terrain.extent
    box = shapely.box(west, -south, east, -north)
    edge = box.exterior.buffer(0.01)
    shapely.prepare(edge)
    faces = []
    for polygon in polygons_of(shapely.intersection(water, box)):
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


def water_mask(water, ground, size: tuple[int, int] | None = None) -> np.ndarray:
    """Share of each cell under water, on the street grid or a given (columns, rows).

    The viewer cuts the ground where it passes half.
    """
    west, north, east, south = ground
    columns, rows = size or (round((east - west) / STREET_STEP_M), round((south - north) / STREET_STEP_M))
    fine = 1 if size else 4
    image = Image.new("L", (columns * fine, rows * fine))
    draw = ImageDraw.Draw(image)
    scale = np.array([columns * fine / (east - west), rows * fine / (south - north)])
    for polygon in polygons_of(water):
        for ring, fill in ((polygon.exterior, 255), *((i, 0) for i in polygon.interiors)):
            points = (np.asarray(ring.coords)[:, :2] * [1, -1] - [west, north]) * scale
            draw.polygon([tuple(p) for p in points], fill=fill)
    # A slight blur turns the stepped edge into a smooth one at the halfway line.
    return np.asarray(image.resize((columns, rows), Image.BOX).filter(ImageFilter.GaussianBlur(1.2)))


@dataclass
class Decks:
    outline: object  # every deck in local (X, -Z)
    heights: Grid  # NaN away from decks

    def sample(self, x, z) -> np.ndarray:
        """Deck height, or NaN away from the decks."""
        g = self.heights
        smooth = g.sample(x, z)
        rows, columns = g.values.shape
        j = np.rint((np.asarray(x) - g.x0) / g.step).astype(int).clip(0, columns - 1)
        i = np.rint((np.asarray(z) - g.z0) / g.step).astype(int).clip(0, rows - 1)
        return np.where(np.isnan(smooth), g.values[i, j], smooth)


def bridge_decks(bridges: np.ndarray, extent) -> Decks:
    """Decks from the survey's bridge points: where they lie, and how high.

    Bare-earth terrain has no bridges, so without these a highway would drop to every street it crosses.
    """
    west, north, east, south = extent
    present = bridges != NONE
    # Points are about a meter apart, so close the gaps between them.
    disk = np.hypot(*np.mgrid[-2:3, -2:3]) <= 2.3
    solid = ndimage.binary_closing(present, disk) | present
    labels, _ = ndimage.label(solid, np.ones((3, 3)))
    columns, rows = round((east - west) / STEP_M) + 1, round((south - north) / STEP_M) + 1
    heights = np.full((rows, columns), np.nan, np.float32)
    outlines, margin = [], 10
    for label, (rs, cs) in enumerate(ndimage.find_objects(labels), 1):
        r0, c0 = max(rs.start - margin, 0), max(cs.start - margin, 0)
        view = np.s_[r0 : rs.stop + margin, c0 : cs.stop + margin]
        own = labels[view] == label
        if own.sum() * CELL_M**2 < MIN_DECK_M2:
            continue
        known = own & present[view]
        weight = ndimage.gaussian_filter(known.astype(np.float32), 2.0)
        total = ndimage.gaussian_filter(np.where(known, bridges[view] / 100, 0).astype(np.float32), 2.0)
        surface = total / np.maximum(weight, 1e-6)
        # One more meter all around, so a deck meets the ground at its ends.
        own = ndimage.binary_dilation(own, np.ones((3, 3)))
        own = ndimage.gaussian_filter(own.astype(np.float32), 2.0) > 0.5  # irons out ragged edges
        boxes = []
        for r in np.flatnonzero(own.any(axis=1)):
            edges = np.flatnonzero(np.diff(np.r_[0, own[r].astype(np.int8), 0]))
            for a, b in edges.reshape(-1, 2):
                x, z = west + (c0 + np.array([a, b])) * CELL_M, north + (r0 + r) * CELL_M
                boxes.append(shapely.box(x[0], -(z + CELL_M), x[1], -z))
        outlines.append(shapely.union_all(boxes).buffer(0).simplify(1.3))
        # Raster cells are 1 m with centers at the half meter; grid points lie on even meters.
        wider = ndimage.binary_dilation(own, np.ones((3, 3)), iterations=2)
        step = round(STEP_M / CELL_M)
        ri, ci = np.arange(-(-r0 // step) * step, r0 + own.shape[0], step), np.arange(-(-c0 // step) * step, c0 + own.shape[1], step)
        pick = np.ix_(ri - r0, ci - c0)
        target = heights[np.ix_(ri // step, ci // step)]
        heights[np.ix_(ri // step, ci // step)] = np.where(wider[pick], surface[pick], target)
    return Decks(shapely.union_all(outlines), Grid(west, north, STEP_M, heights))


def deck_faces(decks: Decks, terrain: Grid) -> list[Rings]:
    """Tops, undersides and sides. A parapet stands wherever stepping off would be a fall."""
    faces = []
    lift = lambda c: np.column_stack([c[:, 0], decks.sample(c[:, 0], -c[:, 1]), -c[:, 1]])  # noqa: E731
    for polygon in polygons_of(decks.outline):
        x0, y0, x1, y1 = polygon.bounds
        xs, ys = (np.arange(np.floor(a / DECK_PIECE_M), np.ceil(b / DECK_PIECE_M)) * DECK_PIECE_M for a, b in ((x0, x1), (y0, y1)))
        gx, gy = (g.ravel() for g in np.meshgrid(xs, ys))
        cells = shapely.box(gx, gy, gx + DECK_PIECE_M, gy + DECK_PIECE_M)
        shapely.prepare(polygon)
        pieces = shapely.intersection(cells[shapely.intersects(cells, polygon)], polygon)
        for part in (p for piece in pieces for p in polygons_of(piece)):
            for triangle in shapely.get_parts(shapely.constrained_delaunay_triangles(part)):
                c = lift(np.asarray(shapely.geometry.polygon.orient(triangle).exterior.coords)[:, :2])
                faces += [[c], [c[::-1] - [0, DECK_THICKNESS_M, 0]]]
        for ring in ring_arrays(shapely.geometry.polygon.orient(polygon.segmentize(DECK_PIECE_M / 2))):
            c = lift(ring)
            clear = c[:, 1] - terrain.sample(c[:, 0], c[:, 2]) > UNDER_DECK_M
            for a, b, high in zip(c[:-1], c[1:], clear[:-1] & clear[1:]):
                low, top = np.array([0, DECK_THICKNESS_M, 0]), np.array([0, PARAPET_M if high else 0.0, 0])
                faces += [[np.array([a - low, b - low, b + top, a - low])], [np.array([a - low, b + top, a + top, a - low])]]
                if high:
                    faces += [[np.array([b, a, a + top, b])], [np.array([b, a + top, b + top, b])]]
    return faces


def sort_levels(roads: list[dict], decks: Decks, terrain: Grid) -> list[dict]:
    """Cut each road where it passes under a deck, and mark the roads that run on one with `on_deck`.

    A stretch that leaves a deck shows its level there: either it meets the ground at deck height, or the
    ground is far below. A stretch that starts or ends in the middle of a deck takes the level of the road it
    joins, because the source splits roads only where they really meet.
    """
    shapely.prepare(decks.outline)
    stretches = []
    joints: dict = {}
    for i, road in enumerate(roads):
        if not decks.outline.intersects(road["line"]):
            continue
        for part in shapely.get_parts(shapely.line_merge(shapely.intersection(road["line"], decks.outline))):
            if part.geom_type != "LineString" or part.length < 1:
                continue
            c = np.asarray(part.coords)[:, :2]
            above = below = False
            for end, inner in ((c[0], c[1]), (c[-1], c[-2])):
                outward = unit(end - inner)
                (dx, dy), out = end - outward, end + outward * 6
                if decks.outline.contains(shapely.Point(end + outward)):
                    joints.setdefault(tuple(np.round(end).tolist()), []).append(len(stretches))
                elif decks.sample(dx, -dy) - terrain.sample(out[0], -out[1]) > UNDER_DECK_M:
                    below = True
                else:
                    above = True
            stretches.append({"road": i, "part": part, "above": True if above else False if below else None})
    spread = [k for k, s in enumerate(stretches) if s["above"] is not None]
    meets: dict = {}
    for group in joints.values():
        for k in group:
            meets.setdefault(k, set()).update(group)
    while spread:
        k = spread.pop(0)
        for other in sorted(meets.get(k, ())):
            if stretches[other]["above"] is None:
                stretches[other]["above"] = stretches[k]["above"]
                spread.append(other)
    cut, on_deck = {}, set()
    for s in stretches:
        if s["above"] is False:
            cut.setdefault(s["road"], []).append(s["part"].buffer(0.01))
        else:
            on_deck.add(s["road"])
    kept = []
    for i, road in enumerate(roads):
        line = shapely.difference(road["line"], shapely.union_all(cut[i])) if i in cut else road["line"]
        if not line.is_empty:
            kept.append({**road, "line": line, "on_deck": i in on_deck})
    return kept


def grade_streets(terrain: Grid, roads: list[dict], decks: Decks) -> None:
    """Smooth the ground along streets, in place. The survey's small bumps would make curbs and markings wobble.

    Only heights from the street itself are averaged, and the ground beside bridges stays as surveyed, so
    walls and embankments keep their edges.
    """
    rows, columns = terrain.values.shape
    image = Image.new("1", (columns, rows))
    draw = ImageDraw.Draw(image)
    for road in roads:
        if road["footway"]:
            continue
        width = round((road["width"] + 2 * GRADE_BESIDE_M) / terrain.step)
        for line in shapely.get_parts(road["line"]):
            points = (np.asarray(line.coords)[:, :2] * [1, -1] - [terrain.x0, terrain.z0]) / terrain.step
            draw.line([tuple(p) for p in points], fill=1, width=width, joint="curve")
    street = np.asarray(image) & np.isnan(decks.heights.values)
    weight = street.astype(np.float32)
    share = ndimage.gaussian_filter(weight, GRADE_CELLS)
    smooth = ndimage.gaussian_filter(terrain.values * weight, GRADE_CELLS) / np.maximum(share, 1e-6)
    terrain.values[street] = smooth[street]


def unit(v: np.ndarray) -> np.ndarray:
    return v / max(np.linalg.norm(v), 1e-9)


def walkable(terrain: Grid, decks: Decks | None, buildings, water) -> np.ndarray:
    """A 1 m grid of cells a walker cannot enter: buildings, and water without a bridge."""
    west, north, east, south = terrain.extent
    rows, columns = round((south - north) / BLOCK_STEP_M) + 1, round((east - west) / BLOCK_STEP_M) + 1
    fine = Grid(west, north, BLOCK_STEP_M, np.zeros((rows, columns), bool))
    if decks is not None:
        water = shapely.difference(water, decks.outline)
    return cells_inside(fine, buildings) | cells_inside(fine, water)


def street_grids(roads: list[dict], ground) -> tuple[np.ndarray, np.ndarray]:
    """Two pictures of the streets on a half-meter grid, as bytes.

    The first is meters from the nearest curb, negative on the roadway, over +-STREET_RANGE_M. The second
    lets the viewer paint markings: signed meters from the center line over the same range, meters to the
    curb of the nearest crossing street from 0 to STREET_RANGE_M, and whether to paint a center line.
    """
    west, north, east, south = ground
    columns, rows = round((east - west) / STREET_STEP_M), round((south - north) / STREET_STEP_M)
    far = lambda: np.full((rows, columns), STREET_RANGE_M, dtype=np.float32)  # noqa: E731
    curb, own, other, center, both = far(), far(), far(), far(), np.zeros((rows, columns), np.uint8)
    major = np.zeros((rows, columns), bool)
    names = sorted({(r["name"] or "", r["width"]) for r in roads if not r["footway"]})
    # Pieces of one street meet end to end, so only a street with another name counts as crossing it.
    for name in dict.fromkeys(n for n, _ in names):
        street, middle, two_way = far(), far(), np.zeros((rows, columns), np.uint8)
        edge, busy, marked = far(), np.zeros((rows, columns), bool), False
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
                    two_way[view][closer] = 255 * (road["two_way"] and road["major"])
                    busy[view][closer] = road["major"]
                    marked |= not road["highway"]
                    # Stretch from a little way out, because a bend right at the curb would make it wobble.
                    stretch = (SIDEWALK_M - CURB_M) / (road["sidewalk"] - CURB_M)
                    outside = np.where(distance > CURB_M, CURB_M + (distance - CURB_M) * stretch, distance)
                    np.minimum(edge[view], outside, out=edge[view])
        np.minimum(curb, edge, out=curb)
        if not marked or max(w for n, w in names if n == name) < MARKED_WIDTH_M:
            continue
        first = street < own
        # Two quiet streets meet without crosswalks.
        crossing = np.where(first, own, street)
        other = np.where(busy | major, np.minimum(other, crossing), other)
        major = np.where(first, busy, major)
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
        if road["footway"] or road["highway"] or road["width"] < MARKED_WIDTH_M:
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


def plant_beside_streets(trees: np.ndarray, curb: np.ndarray, blocked: np.ndarray, ground) -> np.ndarray:
    """Move trunks off roadways and out of walls, because a tree's highest point may hang over either.

    trees: x, z, height, crown radius. A tree with no open ground under its crown is dropped.
    """
    west, north, *_ = ground
    closed = curb < TRUNK_CURB
    step = round(BLOCK_STEP_M / STREET_STEP_M)
    closed |= np.repeat(np.repeat(blocked[:-1, :-1], step, 0), step, 1)
    away, (rows, columns) = ndimage.distance_transform_edt(closed, return_indices=True)
    r = ((trees[:, 1] - north) / STREET_STEP_M).astype(int)
    c = ((trees[:, 0] - west) / STREET_STEP_M).astype(int)
    near = away[r, c] * STREET_STEP_M <= trees[:, 3] + 1
    moved = trees.copy()
    shift = closed[r, c]
    moved[shift, 0] = west + (columns[r, c][shift] + 0.5) * STREET_STEP_M
    moved[shift, 1] = north + (rows[r, c][shift] + 0.5) * STREET_STEP_M
    return moved[near]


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
