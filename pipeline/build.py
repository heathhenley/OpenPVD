"""`make data`: build the static scene from cached sources."""

import hashlib
import json
import shutil
import sys

import numpy as np
import pyproj
import shapely
from shapely.geometry import mapping, shape

from .acquire import (
    ROOT,
    WORK,
    arcgis_layer,
    extract_layers,
    geodatabase,
    load_config,
    read_layer,
    study_square,
    write_json,
)
from .geometry import FT_US, flat_faces, polygons_of, ring_arrays, triangulate
from .glb import LINES, write_glb
from .scene import Scene, assemble

GROUND_PAD_M = 25.0
WATER_Y, MISSING_Y, ROAD_Y, OUTLINE_Y = 0.05, 0.3, 0.15, 0.4


def load_buildings(config: dict) -> tuple[list[dict], list[dict], dict]:
    source = config["buildings"]
    _, bounds = study_square(config)
    archive, provenance = geodatabase(config)
    layers = [source["mesh_layer"], source["footprint_layer"]]
    database = extract_layers(archive, layers, bounds, WORK / f"{config['area']['id']}.sqlite")
    return read_layer(database, layers[0]), read_layer(database, layers[1]), provenance


def name_landmarks(scene: Scene, config: dict, to_local) -> list[dict]:
    report = []
    for item in config["landmarks"]["items"]:
        point = shapely.Point(*to_local(item["lon"], item["lat"]))
        hits = [b for b in scene.buildings if b.outline.contains(point)]
        if len(hits) != 1:
            report.append({"name": item["name"], "id": None, "issue": f"{len(hits)} footprints contain the point"})
            continue
        record = hits[0].record
        record["name"], record["name_source"] = item["name"], item["page"]
        entry = {"name": item["name"], "id": record["id"], "mesh_height_m": record["height_m"]}
        entry["source_height_m"] = record["source_height_m"]
        if published := item.get("published_height_m"):
            entry |= {
                "published_height_m": published,
                "mesh_minus_published_m": round(record["height_m"] - published, 1),
            }
        report.append(entry)
    return report


def load_context(config: dict, origin, bounds, clip) -> tuple[dict, dict, list[dict]]:
    """Water and road surfaces in local (X, -Z), GeoJSON features and per-source provenance."""
    wkid = pyproj.CRS(config["crs"]["horizontal"]).to_epsg()
    margin = config["area"]["context_query_margin_m"] / FT_US
    query = (bounds[0] - margin, bounds[1] - margin, bounds[2] + margin, bounds[3] + margin)
    forward = pyproj.Transformer.from_crs("EPSG:4326", config["crs"]["horizontal"], always_xy=True)

    def local(c):
        return (np.column_stack(forward.transform(c[:, 0], c[:, 1])) - np.array(origin)) * FT_US

    parts, features, sources = {"water": [], "roads": []}, [], []
    for source in config["context"]:
        rows, meta = arcgis_layer(source, query, wkid)
        used = 0
        for row in rows:
            p = row["properties"]
            if p.get("CLASS") in source.get("exclude_classes", []):
                continue
            geometry = shapely.make_valid(shape(row["geometry"]))
            piece = shapely.intersection(shapely.transform(geometry, local), clip)
            if piece.is_empty:
                continue
            used += 1
            if source["kind"] == "roads":
                width = config["road_width_m"][str(p["ROADCLASS"])]
                parts["roads"].append(piece.buffer(width / 2, cap_style="flat"))
                label = {"name": (p["NAME"] or "").strip() or None, "illustrative_width_m": width}
            else:
                parts["water"].append(piece)
                label = {"name": p.get("NAME")}
            features.append(
                {"kind": source["kind"], "source": source["id"], "objectid": p["OBJECTID"], **label, "local": piece}
            )
        sources.append({"meta": meta, "config": source, "features_used": used, "features_read": len(rows)})
    merged = {k: shapely.union_all(v, grid_size=0.001).intersection(clip) for k, v in parts.items()}
    return merged, features, sources


def outline_node(buildings) -> dict:
    positions, indices, start = [], [], 0
    for b in buildings:
        for polygon in polygons_of(b.outline):
            for ring in ring_arrays(polygon):
                n = len(ring) - 1
                positions.append(np.column_stack([ring[:n, 0], np.full(n, OUTLINE_Y), -ring[:n, 1]]))
                indices.append(np.column_stack([np.arange(n), (np.arange(n) + 1) % n]) + start)
                start += n
    return {
        "id": "outlines",
        "positions": np.concatenate(positions),
        "indices": np.concatenate(indices),
        "mode": LINES,
    }


def mesh_node(name: str, mesh) -> dict:
    return {"id": name, "positions": mesh.positions, "normals": mesh.normals, "indices": mesh.indices}


def build(area: str) -> None:
    config = load_config(area)
    origin, bounds = study_square(config)
    half = config["area"]["side_m"] / 2
    meshes, footprints, archive = load_buildings(config)
    scene = assemble(meshes, footprints, origin, half, config)

    crs = config["crs"]["horizontal"]
    forward = pyproj.Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    inverse = pyproj.Transformer.from_crs(crs, "EPSG:4326", always_xy=True)

    def point_to_local(lon, lat):
        x, y = forward.transform(lon, lat)
        return (x - origin[0]) * FT_US, (y - origin[1]) * FT_US

    def to_wgs84(geometry):
        def convert(c):
            projected = c / FT_US + np.array(origin)
            return np.round(np.column_stack(inverse.transform(projected[:, 0], projected[:, 1])), 7)

        return mapping(shapely.transform(geometry, convert))

    landmarks = name_landmarks(scene, config, point_to_local)
    extent = np.array([b.record["bounds"] for b in scene.buildings])
    low = np.minimum(extent[:, 0].min(axis=0), [-half, 0, -half])
    high = np.maximum(extent[:, 1].max(axis=0), [half, 0, half])
    ground = [low[0] - GROUND_PAD_M, low[2] - GROUND_PAD_M, high[0] + GROUND_PAD_M, high[2] + GROUND_PAD_M]
    if max(map(abs, ground)) > half + config["area"]["context_query_margin_m"]:
        raise SystemExit("Buildings extend past the context query; raise context_query_margin_m")
    clip = shapely.box(ground[0], -ground[3], ground[2], -ground[1])
    surfaces, context, context_sources = load_context(config, origin, bounds, clip)

    output = ROOT / f"web/public/data/{area}"
    shutil.rmtree(output, ignore_errors=True)
    output.mkdir(parents=True)
    solid = [b for b in scene.buildings if b.mesh]
    missing = [b for b in scene.buildings if not b.mesh]
    sizes = {
        "buildings.glb": write_glb(output / "buildings.glb", [mesh_node(b.record["id"], b.mesh) for b in solid]),
        "blocks.glb": write_glb(
            output / "blocks.glb", [mesh_node(b.record["id"], b.block) for b in solid if b.block]
        ),
        "context.glb": write_glb(
            output / "context.glb",
            [
                mesh_node("water", triangulate(flat_faces(surfaces["water"], WATER_Y))),
                mesh_node("roads", triangulate(flat_faces(surfaces["roads"], ROAD_Y))),
                outline_node(scene.buildings),
                *(mesh_node(b.record["id"], triangulate(flat_faces(b.outline, MISSING_Y))) for b in missing),
            ],
        ),
    }

    features = [
        {"type": "Feature", "properties": {"kind": "footprint", "id": b.record["id"]}, "geometry": to_wgs84(b.outline)}
        for b in scene.buildings
    ]
    for item in context:
        piece = item.pop("local")
        features.append({"type": "Feature", "properties": item, "geometry": to_wgs84(piece)})
    (output / "context.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": features}, separators=(",", ":"))
    )

    code = [p.read_bytes() for p in sorted((ROOT / "pipeline").glob("*.py"))]
    inputs = [json.dumps(config, sort_keys=True).encode(), str(archive["sha256"]).encode(), *code]
    inputs += [s["meta"]["sha256"].encode() for s in context_sources]
    build_id = hashlib.sha256(b"\0".join(inputs)).hexdigest()[:12]

    source = config["buildings"]
    quality = {
        "build_id": build_id,
        **scene.quality,
        "landmarks": landmarks,
        "context": {
            s["config"]["id"]: {"read": s["features_read"], "used": s["features_used"]} for s in context_sources
        },
        "unresolved": [
            "The city footprint and road services at webgis.providenceri.gov timed out, so city names, heights "
            "and demolition codes were not compared.",
            "Footprints can merge adjoining buildings into one feature, so a selection may cover several addresses.",
            "Ground is flat. Each building is shifted down by its own base elevation.",
        ],
    }
    write_json(output / "quality.json", quality)
    write_json(ROOT / f"reports/{area}-quality.json", quality)
    write_json(output / "features.json", {"build_id": build_id, "features": [b.record for b in scene.buildings]})

    describe = lambda c: {k: c[k] for k in ("title", "vintage", "page", "credit", "terms")}  # noqa: E731
    write_json(
        output / "manifest.json",
        {
            "schema_version": 1,
            "build_id": build_id,
            "area": config["area"]["id"],
            "title": config["area"]["title"],
            "data_kind": "real",
            "study": {
                "center_wgs84": [config["area"]["center_lon"], config["area"]["center_lat"]],
                "side_m": config["area"]["side_m"],
                "projected_bounds_ftus": [round(b, 4) for b in bounds],
                "ground_local_m": [round(float(v), 2) for v in ground],
            },
            "coordinates": {
                "horizontal": crs,
                "vertical": config["crs"]["vertical"],
                "origin_ftus": [round(o, 6) for o in origin],
                "meters_per_unit": FT_US,
                "axes": "Right-handed, meters. +X east, +Y up, -Z north.",
                "ground_mode": "flat",
                "ground_note": "Each building is translated so its base plane sits at Y = 0. "
                "base_elevation_m keeps the NAVD88 elevation.",
                "datum_note": "WGS84 and NAD83(2011) are treated as coincident, an offset of about 1 m.",
            },
            "sources": [
                {"id": source["source_id"], "role": "buildings", **describe(source), "provenance": archive},
                *(
                    {"id": s["config"]["id"], "role": s["config"]["kind"], **describe(s["config"])}
                    | {"provenance": s["meta"]}
                    for s in context_sources
                ),
            ],
            "names_source": config["landmarks"]["source"],
            "assets": {name: {"path": name, "bytes": size} for name, size in sizes.items()}
            | {name: {"path": name} for name in ("features.json", "context.geojson", "quality.json")},
            "counts": {
                "buildings": len(scene.buildings),
                "native_mesh": len([b for b in solid if b.record["geometry"] == "native_mesh"]),
                "extrusion": len([b for b in solid if b.record["geometry"] == "extrusion"]),
                "outline_only": len(missing),
                "comparable": scene.quality["comparison"]["comparable_buildings"],
            },
            "camera": config["camera"],
        },
    )
    print(json.dumps({"build_id": build_id, "sizes": sizes, "sources": scene.quality["sources"]}, indent=1))


if __name__ == "__main__":
    build(sys.argv[1])
