"""House walls that stand inside the roof edge.

The source drops every roof edge straight to the ground, which leaves houses without eaves. LiDAR hits on the walls
of 129 houses in 12 neighborhood blocks put the real walls about 0.40 m further in.
"""

import numpy as np
import shapely

from .facades import is_house
from .geometry import Mesh, merge, polygons_of, ring_arrays, triangulate

INSET_M = 0.40
MIN_AREA_M2 = 60.0  # smaller buildings, mostly garages, were not measured
ROOF_TYPES = ("slanted", "multiple horizontal")
JOG_M = 0.3  # shorter jogs in the outline come from the survey, not the house
EDGE_M = 0.18  # assumed thickness of a roof
STEP_M = 0.25
FLAT = 0.05  # vertical part of the normal above which a face is roof
OUTER_WALL_M = 0.5  # walls that start this close to the base are outer walls, higher ones stand on a lower roof
UNSUPPORTED_M = 1.0  # a roof may reach this far past the new walls
MIN_COVER = 0.98  # share of the new walls that must meet a roof


def has_eaves(record: dict, footprint_area: float) -> bool:
    """The kind of house the inset was measured on. Downtown is left out by the caller."""
    return (
        record["geometry"] == "native_mesh"
        and is_house(record["height_m"], footprint_area)
        and footprint_area > MIN_AREA_M2
        and record["roof_type"] in ROOF_TYPES
    )


def roof_height(mesh: Mesh, points: np.ndarray) -> np.ndarray:
    """Highest roof above each local (X, -Z) point, NaN where there is none."""
    t = mesh.triangles()[mesh.normals[mesh.indices[:, 0], 1] > FLAT]
    a, b, c = (t[:, k][:, [0, 2]] * [1, -1] for k in range(3))
    cross = lambda u, v: u[..., 0] * v[..., 1] - u[..., 1] * v[..., 0]  # noqa: E731
    whole = cross(b - a, c - a)
    t, a, b, c, whole = (v[np.abs(whole) > 1e-9] for v in (t, a, b, c, whole))
    p = points[:, None]
    u, v = cross(p - a, c - a) / whole, cross(b - a, p - a) / whole
    height = t[:, 0, 1] + u * (t[:, 1, 1] - t[:, 0, 1]) + v * (t[:, 2, 1] - t[:, 0, 1])
    height = np.where((u >= -1e-3) & (v >= -1e-3) & (u + v <= 1 + 1e-3), height, -np.inf).max(axis=1, initial=-np.inf)
    return np.where(np.isfinite(height), height, np.nan)


def under_roof(mesh: Mesh, a: np.ndarray, b: np.ndarray, inward: float) -> tuple[np.ndarray, float]:
    """The roof line above a straight run from a to b, and the share of it that has a roof.

    Heights are read a little to the inside and away from the corners, where neighboring faces meet.
    """
    length = np.hypot(*(b - a))
    along = (b - a) / length
    at = np.linspace(0, length, max(2, int(np.ceil(length / STEP_M)) + 1))
    margin = min(0.02, length / 4)
    y = roof_height(mesh, a + along * at.clip(margin, length - margin)[:, None] + np.array([-along[1], along[0]]) * inward)
    found = np.isfinite(y)
    if not found.any():
        return np.empty((0, 3)), 0.0
    line = np.array(shapely.LineString(np.column_stack([at, np.interp(at, at[found], y[found])])).simplify(0.04).coords)
    x, north = (a + along * line[:, :1]).T
    return np.column_stack([x, line[:, 1], -north]), found.mean()


def runs(shape):
    """Straight pieces of every ring, with the inside on their left."""
    for polygon in polygons_of(shape):
        for ring in ring_arrays(shapely.geometry.polygon.orient(polygon)):
            for a, b in zip(ring[:-1], ring[1:]):
                if np.hypot(*(b - a)) > 0.02:
                    yield a, b


def part_of(mesh: Mesh, triangles: np.ndarray) -> Mesh:
    used, indices = np.unique(mesh.indices[triangles], return_inverse=True)
    face = np.unique(mesh.face[used], return_inverse=True)[1]
    return Mesh(mesh.positions[used], mesh.normals[used], indices.reshape(-1, 3), face)


def move_walls(outline, mesh: Mesh):
    """(mesh, wall outline, roof trim) with the outer walls moved in, or None where that does not fit.

    The mesh keeps every roof face. The trim is the underside and edge of the roof, which never has windows.

    outline is in local (X, -Z) and the mesh stands on its base plane at height 0.
    """
    tidy = outline.simplify(JOG_M)
    walls = tidy.buffer(-INSET_M, join_style="mitre", mitre_limit=3)
    if walls.is_empty or shapely.hausdorff_distance(outline, walls) > UNSUPPORTED_M:
        return None
    faces, cover, lengths = [], [], []
    for a, b in runs(walls):
        top, share = under_roof(mesh, a, b, 0)
        cover.append(share)
        lengths.append(np.hypot(*(b - a)))
        if share:
            low = [[a[0], 0, -a[1]], [b[0], 0, -b[1]]]
            faces.append([np.vstack([low, top[::-1] - [0, 0.02, 0], low[:1]])])
    if min(cover) == 0 or np.average(cover, weights=lengths) < MIN_COVER:
        return None

    lowest = np.full(mesh.face.max() + 1, np.inf)
    np.minimum.at(lowest, mesh.face, mesh.positions[:, 1])
    rise, low = mesh.normals[mesh.indices[:, 0], 1], lowest[mesh.face[mesh.indices[:, 0]]]
    kept = part_of(mesh, (rise > FLAT) | ((low > OUTER_WALL_M) & (rise > -0.5)))
    roof = part_of(mesh, rise > FLAT)
    below = Mesh(roof.positions - [0, EDGE_M, 0], -roof.normals, roof.indices[:, ::-1], roof.face)
    edge = []
    for a, b in runs(outline):
        top, share = under_roof(mesh, a, b, 0.03)
        if share > 0.5:
            edge.append([np.vstack([top - [0, EDGE_M, 0], top[::-1], top[:1] - [0, EDGE_M, 0]])])
    return merge(kept, triangulate(faces)), walls, merge(below, triangulate(edge))
