"""Surface parsing, triangulation and the coordinate contract. No planar operation ever touches Z."""

import struct
from dataclasses import dataclass

import mapbox_earcut
import numpy as np
import shapely

FT_US = 1200 / 3937  # meters per US survey foot
MIN_AREA_M2 = 1e-6

Rings = list[np.ndarray]  # exterior first, then holes; each closed, N x 3


def parse_surfaces(wkb: bytes) -> list[Rings]:
    """Flatten a WKB Polygon, Triangle, TIN, PolyhedralSurface or nested collection into its faces.

    GDAL returns multipatches as collections of TINs and polygons. GEOS cannot read TINs, so the
    bytes are read directly.
    """
    faces: list[Rings] = []

    def read(offset: int) -> int:
        order = "<" if wkb[offset] else ">"
        (code,) = struct.unpack_from(order + "I", wkb, offset + 1)
        (count,) = struct.unpack_from(order + "I", wkb, offset + 5)
        offset += 9
        has_z = bool(code & 0x80000000) or (code & 0x7FFFFFFF) // 1000 == 1
        kind = (code & 0x7FFFFFFF) % 1000
        if not has_z:
            raise ValueError(f"surface lost its Z values (WKB type {code})")
        if kind in (3, 17):  # Polygon, Triangle
            rings = []
            for _ in range(count):
                (points,) = struct.unpack_from(order + "I", wkb, offset)
                rings.append(np.frombuffer(wkb, order + "f8", points * 3, offset + 4).reshape(points, 3))
                offset += 4 + points * 24
            if rings:
                faces.append(rings)
        elif kind in (6, 7, 15, 16):  # MultiPolygon, GeometryCollection, PolyhedralSurface, TIN
            for _ in range(count):
                offset = read(offset)
        else:
            raise ValueError(f"unsupported surface type {kind}")
        return offset

    read(0)
    return faces


def to_local(points: np.ndarray, origin: tuple[float, float], base_z: float) -> np.ndarray:
    """(east, north, up) in US survey feet to right-handed Y-up meters: X east, Y up, Z south."""
    return np.column_stack(
        [
            (points[:, 0] - origin[0]) * FT_US,
            (points[:, 2] - base_z) * FT_US,
            -(points[:, 1] - origin[1]) * FT_US,
        ]
    )


def area_vector(ring: np.ndarray) -> np.ndarray:
    """Newell normal scaled by area, computed near the ring's own origin for precision."""
    x, y, z = (ring - ring[0]).T
    a, b, c = (np.r_[v[1:], v[:1]] for v in (x, y, z))  # each point's successor
    return np.array([(y * c - z * b).sum(), (z * a - x * c).sum(), (x * b - y * a).sum()]) / 2


def open_ring(ring: np.ndarray) -> np.ndarray:
    """Drop the closing point and consecutive repeats."""
    return ring[np.any(np.abs(ring - np.roll(ring, 1, axis=0)) > 1e-9, axis=1)]


@dataclass
class Mesh:
    positions: np.ndarray  # V x 3, meters, float64
    normals: np.ndarray  # V x 3
    indices: np.ndarray  # T x 3
    face: np.ndarray  # V, source face of each vertex
    dropped_faces: int = 0  # faces without area
    area_error: float = 0.0  # largest per-face difference between triangles and polygon, m2

    def triangles(self) -> np.ndarray:
        return self.positions[self.indices]

    def volume(self) -> float:
        """Signed volume; positive when faces wind outward."""
        t = self.triangles() - self.positions.mean(axis=0)
        return float(np.einsum("ij,ij->", t[:, 0], np.cross(t[:, 1], t[:, 2])) / 6)

    def roof_outline(self):
        """Planar union of upward faces in (X, -Z), so an open courtyard stays open."""
        t = self.triangles()
        up = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        up_facing = up[:, 1] > 0.05 * np.linalg.norm(up, axis=1)
        flat = t[up_facing][:, :, [0, 2]] * [1, -1]
        return shapely.union_all(shapely.polygons(flat), grid_size=0.001)


def triangulate(faces: list[Rings]) -> Mesh:
    """Triangulate each face in its own plane. Vertices are per face, which keeps shading flat."""
    positions, normals, indices, face = [], [], [], []
    start, dropped, area_error = 0, 0, 0.0
    for rings in faces:
        rings = [r for r in map(open_ring, rings) if len(r) >= 3]
        vector = area_vector(rings[0]) if rings else np.zeros(3)
        area = np.linalg.norm(vector)
        if area < MIN_AREA_M2:
            dropped += 1
            continue
        normal = vector / area
        u = np.cross(normal, [1.0, 0, 0] if abs(normal[0]) < 0.9 else [0, 1.0, 0])
        u /= np.linalg.norm(u)
        v = np.cross(normal, u)
        points = np.concatenate(rings)
        plane = (points - points[0]) @ np.column_stack([u, v])
        ends = np.cumsum([len(r) for r in rings]).astype(np.uint32)
        tris = mapbox_earcut.triangulate_float64(plane, ends).reshape(-1, 3).astype(np.int64)
        a, b, c = (plane[tris[:, i]] for i in range(3))
        signed = ((b - a)[:, 0] * (c - a)[:, 1] - (b - a)[:, 1] * (c - a)[:, 0]) / 2
        tris[signed < 0] = tris[signed < 0][:, ::-1]
        tris = tris[np.abs(signed) > MIN_AREA_M2]
        if not len(tris):
            dropped += 1
            continue
        holes = sum(abs(area_vector(r) @ normal) for r in rings[1:])
        area_error = max(area_error, abs(np.abs(signed).sum() - (area - holes)))
        positions.append(points)
        normals.append(np.tile(normal, (len(points), 1)))
        indices.append(tris + start)
        face.append(np.full(len(points), len(face)))
        start += len(points)
    if not positions:
        return Mesh(np.empty((0, 3)), np.empty((0, 3)), np.empty((0, 3), int), np.empty(0, int), dropped)
    arrays = (np.concatenate(a) for a in (positions, normals, indices, face))
    return Mesh(*arrays, dropped, area_error)


def merge(a: Mesh, b: Mesh) -> Mesh:
    """Both meshes as one. b's faces keep separate numbers from a's."""
    if not len(b.indices):
        return a
    join = lambda name, shift=0: np.concatenate([getattr(a, name), getattr(b, name) + shift])  # noqa: E731
    return Mesh(join("positions"), join("normals"), join("indices", len(a.positions)), join("face", a.face.max() + 1))


def orient_outward(mesh: Mesh) -> bool:
    """Reverse an inside-out mesh in place. Returns True when it had to be flipped."""
    if mesh.volume() >= 0:
        return False
    mesh.indices = mesh.indices[:, ::-1]
    mesh.normals = -mesh.normals
    return True


def polygons_of(shape) -> list:
    return [p for p in shapely.get_parts(shape, return_index=False) if p.geom_type == "Polygon" and not p.is_empty]


def flat_faces(shape, y: float) -> list[Rings]:
    """Upward faces at height y for a polygon given in local (X, -Z)."""
    faces = []
    for p in polygons_of(shape):
        p = shapely.geometry.polygon.orient(p)  # counter-clockwise exterior faces up
        faces.append([np.column_stack([r[:, 0], np.full(len(r), y), -r[:, 1]]) for r in ring_arrays(p)])
    return faces


def ring_arrays(polygon) -> list[np.ndarray]:
    return [np.asarray(r.coords)[:, :2] for r in (polygon.exterior, *polygon.interiors)]


def extrude(shape, height: float) -> list[Rings]:
    """Closed prism from a polygon in local (X, -Z), including courtyards and multiple parts."""
    faces = []
    for p in polygons_of(shape):
        top = flat_faces(p, height)[0]
        faces.append(top)
        faces.append([r[::-1] * [1, 0, 1] for r in top])
        for ring in top:
            for a, b in zip(ring[:-1], ring[1:]):
                low_a, low_b = a * [1, 0, 1], b * [1, 0, 1]
                faces.append([np.array([low_a, low_b, b, a, low_a])])
    return faces
