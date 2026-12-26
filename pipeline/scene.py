"""Turn source records into features. Pure functions, so fixtures run the same code as real data."""

from dataclasses import dataclass, field

import numpy as np
import shapely

from .geometry import (
    FT_US,
    Mesh,
    extrude,
    orient_outward,
    parse_surfaces,
    polygons_of,
    to_local,
    triangulate,
)

DUPLICATE_IOU = 0.99
OVERLAP_LIMIT = 0.2  # share of a mesh-less footprint already covered by placed buildings
BELOW_BASE_M = 0.1
PEAK_TOLERANCE_M = 1.0
COURTYARD_MIN_M2 = 20.0
OUTSIDE = "outside the city"


@dataclass
class Building:
    record: dict
    outline: object  # planar geometry in local (X, -Z), or None
    mesh: Mesh | None = None
    block: Mesh | None = None


@dataclass
class Scene:
    buildings: list[Building]
    quality: dict = field(default_factory=dict)


def iou(a, b) -> float:
    shared = shapely.intersection(a, b, grid_size=0.001).area
    return shared / (a.area + b.area - shared) if shared else 0.0


def link(own_id, outline, footprints: dict, tree, keys: list, min_iou: float, min_lead: float):
    """Find a mesh's footprint: its own ID if the shapes agree, otherwise a clear spatial winner.

    Returns (footprint id or None, method, score).
    """
    if own_id in footprints:
        score = iou(outline, footprints[own_id])
        if score >= min_iou:
            return own_id, "source_id", score
    scores = sorted(((iou(outline, footprints[keys[i]]), keys[i]) for i in tree.query(outline)), reverse=True)
    if not scores:
        return None, "none", 0.0
    lead = scores[0][0] - (scores[1][0] if len(scores) > 1 else 0.0)
    if scores[0][0] >= min_iou and lead >= min_lead:
        return scores[0][1], "spatial", scores[0][0]
    return None, "ambiguous", scores[0][0]


def drop_duplicates(footprints: dict, preferred: set) -> tuple[dict, list[dict]]:
    """Keep one of each set of coincident footprints, preferring the one a mesh refers to."""
    keys = sorted(footprints, key=lambda k: (k not in preferred, k))
    tree = shapely.STRtree([footprints[k] for k in keys])
    dropped: dict = {}
    for i, key in enumerate(keys):
        if key in dropped:
            continue
        for j in tree.query(footprints[key]):
            other = keys[j]
            if j > i and other not in dropped and iou(footprints[key], footprints[other]) >= DUPLICATE_IOU:
                dropped[other] = key
    kept = {k: v for k, v in sorted(footprints.items()) if k not in dropped}
    return kept, [{"id": k, "reason": f"duplicate of footprint {v}"} for k, v in sorted(dropped.items())]


def convert_mesh(wkb: bytes, base_ft: float, origin) -> Mesh:
    faces = [[to_local(ring, origin, base_ft) for ring in rings] for rings in parse_surfaces(wkb)]
    return triangulate(faces)


def prepare_mesh(job: tuple) -> tuple:
    """(mesh, outline, None) or (None, None, why not). Top level, so a process pool can run it."""
    wkb, base_ft, origin = job
    try:
        mesh = convert_mesh(wkb, base_ft, origin)
    except ValueError as error:
        return None, None, str(error)
    if not len(mesh.indices) or not np.isfinite(mesh.positions).all():
        return None, None, "no usable triangles"
    return mesh, mesh.roof_outline(), None


def prepare_block(job: tuple) -> Mesh:
    return triangulate(extrude(*job))


def assemble(meshes: list[dict], footprints: list[dict], origin, area, config: dict, run=map) -> Scene:
    """Build every feature that meets the area, a planar shape in local (X, -Z).

    meshes: OBJECTID, BuildingID, min_z and max_z in meters, and the 3D surface as wkb in US survey feet.
    footprints: bID, wkb, and optionally a verified height_m for extrusion.
    run: how to map the slow, independent steps, such as a process pool's map.
    """
    prefix = config["buildings"]["source_id"]
    shapely.prepare(area)
    excluded, rejected, notes = [], [], []

    planar, heights = {}, {}
    for row in footprints:
        shape = shapely.transform(
            shapely.force_2d(shapely.from_wkb(row["wkb"])), lambda c: (c - np.array(origin)) * FT_US
        )
        if not shape.is_valid:
            shape = shapely.make_valid(shape)
        if not polygons_of(shape):
            rejected.append({"layer": "footprints", "id": row["bID"], "reason": "no polygon area"})
        elif not shape.intersects(area):
            excluded.append({"layer": "footprints", "id": row["bID"], "reason": OUTSIDE})
        else:
            planar[row["bID"]] = shape
            heights[row["bID"]] = row.get("height_m")
    planar, duplicates = drop_duplicates(planar, {row["BuildingID"] for row in meshes})
    excluded += [{"layer": "footprints", **d} for d in duplicates]
    keys = list(planar)
    tree = shapely.STRtree([planar[k] for k in keys])

    buildings: list[Building] = []
    placed: dict = {}
    flipped = dropped_faces = 0
    prepared = run(prepare_mesh, ((row["wkb"], row["min_z"] / FT_US, origin) for row in meshes))
    for row, (mesh, outline, problem) in zip(meshes, prepared):
        ident = {"layer": "meshes", "id": row["BuildingID"], "objectid": row["OBJECTID"]}
        if problem:
            rejected.append({**ident, "reason": problem})
            continue
        dropped_faces += mesh.dropped_faces
        if not outline.intersects(area):
            excluded.append({**ident, "reason": OUTSIDE})
            continue
        flipped += orient_outward(mesh)

        match, method, score = link(row["BuildingID"], outline, planar, tree, keys, **config["matching"])
        flags = []
        if match in placed:
            notes.append({**ident, "issue": f"footprint {match} already has mesh {placed[match]}"})
            match, method = None, "conflict"
        if match is None:
            feature_id = f"{prefix}-mesh{row['OBJECTID']}"
            flags.append("no_footprint_match")
            notes.append({**ident, "issue": f"no footprint match ({method}, best IoU {score:.2f})"})
        else:
            placed[match] = row["OBJECTID"]
            feature_id = f"{prefix}-{match}"
            if match != row["BuildingID"]:
                flags.append("source_id_conflict")
                notes.append({**ident, "issue": f"source ID points elsewhere; shape matches footprint {match}"})

        height = float(mesh.positions[:, 1].max())
        source_height = float(row["max_z"] - row["min_z"])
        depth = float(-mesh.positions[:, 1].min())
        if abs(height - source_height) > PEAK_TOLERANCE_M:
            flags.append("peak_differs_from_source")
        if depth > BELOW_BASE_M:
            flags.append("vertices_below_base")
        buildings.append(
            Building(
                {
                    "id": feature_id,
                    "name": None,
                    "geometry": "native_mesh",
                    "height_m": round(height, 2),
                    "base_elevation_m": round(float(row["min_z"]), 2),
                    "height_method": "Base plane to highest mesh vertex",
                    "source_height_m": round(source_height, 2),
                    "comparison_id": None if match is None else f"{prefix}-footprint-{match}",
                    "match": {"method": method, "score": round(score, 3)},
                    "sources": [
                        {"layer": "Building_Models_3D", "objectid": row["OBJECTID"], "id": row["BuildingID"]},
                        *([] if match is None else [{"layer": "Building_Footprints", "id": match}]),
                    ],
                    "lod": row.get("optimal_lo"),
                    "roof_type": row.get("roof_type"),
                    "roof_rmse_m": None if row.get("rmse_lod22") is None else round(row["rmse_lod22"], 2),
                    "crosses_boundary": not outline.within(area),
                    "depth_below_base_m": round(max(depth, 0.0), 2),
                    "flags": flags,
                },
                planar.get(match, outline if match is None else None),
                mesh,
            )
        )
    linked = [b for b in buildings if b.record["comparison_id"]]
    for b, block in zip(linked, run(prepare_block, ((b.outline, float(b.mesh.positions[:, 1].max())) for b in linked))):
        b.block = block

    solid = shapely.STRtree([b.outline for b in buildings]) if buildings else None
    for key in keys:
        if key in placed:
            continue
        shape, height = planar[key], heights[key]
        covered = 0.0
        if solid is not None:
            near = [buildings[i].outline for i in solid.query(shape)]
            covered = shapely.union_all(near).intersection(shape).area / shape.area if near else 0.0
        if covered > OVERLAP_LIMIT:
            excluded.append(
                {"layer": "footprints", "id": key, "reason": f"{covered:.0%} covered by buildings already placed"}
            )
            continue
        usable = height is not None and height > 0
        prism = triangulate(extrude(shape, height)) if usable else None
        buildings.append(
            Building(
                {
                    "id": f"{prefix}-{key}",
                    "name": None,
                    "geometry": "extrusion" if usable else "outline_only",
                    "height_m": round(height, 2) if usable else None,
                    "base_elevation_m": None,
                    "height_method": "Documented footprint height" if usable else None,
                    "source_height_m": None,
                    "comparison_id": f"{prefix}-footprint-{key}",
                    "match": None,
                    "sources": [{"layer": "Building_Footprints", "id": key}],
                    "lod": None,
                    "roof_type": None,
                    "roof_rmse_m": None,
                    "crosses_boundary": not shape.within(area),
                    "depth_below_base_m": None,
                    "flags": [] if usable else ["missing_height"],
                },
                shape,
                prism,
            )
        )

    buildings.sort(key=lambda b: b.record["id"])
    for b in buildings:
        shown = b.mesh or triangulate(extrude(b.outline, 0.1))
        low, high = shown.positions.min(axis=0), shown.positions.max(axis=0)
        b.record["bounds"] = [[round(float(v), 2) for v in low], [round(float(v), 2) for v in high]]
        b.record["triangles"] = len(b.mesh.indices) if b.mesh else 0

    return Scene(
        buildings, summarize(buildings, meshes, footprints, excluded, rejected, notes, flipped, dropped_faces)
    )


def summarize(buildings, meshes, footprints, excluded, rejected, notes, flipped, dropped_faces) -> dict:
    count = lambda rows, layer: sum(r["layer"] == layer for r in rows)  # noqa: E731
    by = lambda kind: [b for b in buildings if b.record["geometry"] == kind]  # noqa: E731
    native = by("native_mesh")
    linked = [b for b in native if b.block]
    sources = {
        "meshes": {
            "read": len(meshes),
            "displayed": len(native),
            "excluded": count(excluded, "meshes"),
            "rejected": count(rejected, "meshes"),
            "unmatched": sum(b.block is None for b in native),
        },
        "footprints": {
            "read": len(footprints),
            "linked_to_mesh": len(linked),
            "extruded": len(by("extrusion")),
            "outline_only": len(by("outline_only")),
            "excluded": count(excluded, "footprints"),
            "rejected": count(rejected, "footprints"),
        },
    }
    m, f = sources["meshes"], sources["footprints"]
    if m["read"] != m["displayed"] + m["excluded"] + m["rejected"]:
        raise AssertionError(f"mesh counts do not reconcile: {m}")
    if f["read"] != sum(v for k, v in f.items() if k != "read"):
        raise AssertionError(f"footprint counts do not reconcile: {f}")

    courtyards = []
    for b in linked:
        roof = b.mesh.roof_outline()
        for p in polygons_of(b.outline):
            for ring in p.interiors:
                hole = shapely.Polygon(ring)
                if hole.area >= COURTYARD_MIN_M2:
                    courtyards.append((b.record["id"], hole.area, roof.intersection(hole).area / hole.area))
    ratios = np.array([b.mesh.volume() / b.block.volume() for b in linked])
    scores = np.array([b.record["match"]["score"] for b in linked])
    flagged = lambda flag: sorted(b.record["id"] for b in buildings if flag in b.record["flags"])  # noqa: E731
    percentiles = lambda v: [round(float(x), 3) for x in np.percentile(v, [0, 5, 50, 95, 100])] if len(v) else []  # noqa: E731
    return {
        "displayed": len(buildings),
        "sources": sources,
        "height_coverage": {
            "known": sum(b.record["height_m"] is not None for b in buildings),
            "missing": flagged("missing_height"),
            "nonpositive_source_heights": sum((r["max_z"] - r["min_z"]) <= 0 for r in meshes),
        },
        "matching": {
            "by_source_id": sum(b.record["match"]["method"] == "source_id" for b in linked),
            "by_shape": sum(b.record["match"]["method"] == "spatial" for b in linked),
            "iou_p0_p5_p50_p95_p100": percentiles(scores),
        },
        "geometry": {
            "triangles": sum(b.record["triangles"] for b in buildings),
            "vertices": sum(len(b.mesh.positions) for b in buildings if b.mesh),
            "zero_area_faces_dropped": dropped_faces,
            "inside_out_meshes_flipped": flipped,
            "faces_with_triangulation_error_over_1m2": sorted(
                b.record["id"] for b in native if b.mesh.area_error > 1.0
            ),
        },
        "roof_checks": {
            "peak_differs_from_source_by_over_1m": {
                i: next(
                    round(b.record["height_m"] - b.record["source_height_m"], 2)
                    for b in native
                    if b.record["id"] == i
                )
                for i in flagged("peak_differs_from_source")
            },
            "vertices_below_base": flagged("vertices_below_base"),
            "courtyards_over_20m2": len(courtyards),
            "courtyards_mostly_roofed_over": [
                {"id": i, "area_m2": round(a), "covered": round(c, 2)} for i, a, c in courtyards if c > 0.5
            ],
        },
        "comparison": {
            "comparable_buildings": len(linked),
            "mesh_volume_share_of_block_p0_p5_p50_p95_p100": percentiles(ratios),
        },
        "excluded": excluded,
        "rejected": rejected,
        "review_notes": notes,
    }
