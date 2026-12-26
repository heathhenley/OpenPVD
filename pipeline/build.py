"""`make data`: build the static scene from cached sources."""

import hashlib
import json
import shutil
import sys
from dataclasses import replace

import numpy as np
import pyproj
import shapely
from PIL import Image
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
from .facades import (
    facade_for,
    load_aerial,
    load_reviewed,
    photo_lean,
    texture_coordinates,
    wall_colors,
    write_aerial,
)
from .geometry import FT_US, flat_faces, merge, polygons_of, ring_arrays, triangulate
from .glb import LINES, write_glb
from .ground import (
    bank_walls,
    bridge_decks,
    deck_faces,
    load_terrain,
    load_trees,
    place_lamps,
    raise_banks,
    skirt,
    street_grids,
    walkable,
    water_mask,
)
from .scene import Scene, assemble

GROUND_PAD_M = 25.0
MISSING_Y, OUTLINE_Y = 0.3, 0.4  # above the ground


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


def load_context(config: dict, origin, bounds, clip) -> tuple:
    """Water and streets in local (X, -Z), GeoJSON features and per-source provenance."""
    wkid = pyproj.CRS(config["crs"]["horizontal"]).to_epsg()
    margin = config["area"]["context_query_margin_m"] / FT_US
    query = (bounds[0] - margin, bounds[1] - margin, bounds[2] + margin, bounds[3] + margin)
    forward = pyproj.Transformer.from_crs("EPSG:4326", config["crs"]["horizontal"], always_xy=True)

    def local(c):
        return (np.column_stack(forward.transform(c[:, 0], c[:, 1])) - np.array(origin)) * FT_US

    water, roads, features, sources = [], [], [], []
    for source in config["context"]:
        rows, meta = arcgis_layer(source, query, wkid)
        used = 0
        for row in rows:
            p = row["properties"]
            if p.get("roadclass") in source.get("exclude_classes", []):
                continue
            geometry = shapely.make_valid(shape(row["geometry"]))
            piece = shapely.intersection(shapely.transform(geometry, local), clip)
            if piece.is_empty:
                continue
            used += 1
            if source["kind"] == "roads":
                kind, one_way = p["roadclass"], p["oneway"] == "Y"
                width = config["road_width_m"].get(str(kind), config["road_width_m"]["default"])[one_way]
                # The source shouts. Route numbers such as US-6 stay as they are.
                words = (p["fullname"] or "").split()
                name = " ".join(w if any(c.isdigit() for c in w) else w.capitalize() for w in words) or None
                footway = kind in source["footway_classes"]
                roads.append({"line": piece, "name": name, "width": width, "footway": footway, "two_way": not one_way})
                label = {"name": name, "illustrative_width_m": width, "footway": footway}
            else:
                water.append(piece)
                label = {"name": p.get("NAME")}
            features.append(
                {"kind": source["kind"], "source": source["id"], "objectid": p["OBJECTID"], **label, "local": piece}
            )
        sources.append({"meta": meta, "config": source, "features_used": used, "features_read": len(rows)})
    for bridge in config["footbridges"]:
        line = shapely.LineString([(x, -z) for x, z in bridge["points"]])
        roads.append({"line": line, "name": bridge["name"], "width": bridge["width_m"], "footway": True, "two_way": True})
    return shapely.union_all(water, grid_size=0.001).intersection(clip), roads, features, sources


def outline_node(buildings, terrain) -> dict:
    positions, indices, start = [], [], 0
    for b in buildings:
        for polygon in polygons_of(b.outline):
            for ring in ring_arrays(polygon):
                n = len(ring) - 1
                height = terrain.sample(ring[:n, 0], -ring[:n, 1]) + OUTLINE_Y
                positions.append(np.column_stack([ring[:n, 0], height, -ring[:n, 1]]))
                indices.append(np.column_stack([np.arange(n), (np.arange(n) + 1) % n]) + start)
                start += n
    return {
        "id": "outlines",
        "positions": np.concatenate(positions),
        "indices": np.concatenate(indices),
        "mode": LINES,
    }


def mesh_node(name: str, mesh, uvs=()) -> dict:
    return {"id": name, "positions": mesh.positions, "normals": mesh.normals, "indices": mesh.indices, "uvs": uvs}


def lift(mesh, height: float):
    return replace(mesh, positions=mesh.positions + [0, height, 0])


def building_nodes(solid, terrain, images, ground, reviewed) -> tuple[list[dict], list[dict]]:
    """Meshes and blocks at their real elevation. Records gain their wall look and absolute bounds."""
    lean = photo_lean([b.mesh for b in solid], images, ground)
    colors = wall_colors([b.mesh for b in solid], lean, images, ground)
    meshes, blocks = [], []
    for b, shift, color in zip(solid, lean, colors):
        r = b.record
        base = r["base_elevation_m"]
        if base is None:
            center = b.outline.representative_point()
            base = float(terrain.sample(center.x, -center.y))
        low, high = r["bounds"]
        r["bounds"] = [[v[0], round(v[1] + base, 2), v[2]] for v in (low, high)]
        r["facade"] = facade_for(r, b.outline.area, color, reviewed)
        mesh = merge(lift(b.mesh, base), triangulate(skirt(b.outline, base, terrain)))
        uvs = texture_coordinates(mesh, r["height_m"], base, shift, ground)
        meshes.append(mesh_node(r["id"], mesh, uvs))
        if b.block:
            blocks.append(mesh_node(r["id"], lift(b.block, base)))
    return meshes, blocks


def write_png(path, pixels: np.ndarray) -> int:
    Image.fromarray(pixels).save(path, optimize=True)
    return path.stat().st_size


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
    water, roads, context, context_sources = load_context(config, origin, bounds, clip)
    terrain, terrain_meta = load_terrain(config["terrain"], origin, ground)
    images, aerial_meta = load_aerial(config["aerial"], origin, ground)
    water_level = raise_banks(terrain, water)
    decks = bridge_decks(roads, water, terrain)
    walk, blocked = walkable(terrain, decks, shapely.union_all([b.outline for b in scene.buildings]), water)
    corners = [inverse.transform(origin[0] + x / FT_US, origin[1] - z / FT_US) for x in ground[::2] for z in ground[1::2]]
    lon, lat = zip(*corners)
    trees, trees_meta = load_trees(
        config["trees"], (min(lon), min(lat), max(lon), max(lat)), point_to_local, blocked, ground
    )

    output = ROOT / f"web/public/data/{area}"
    shutil.rmtree(output, ignore_errors=True)
    output.mkdir(parents=True)
    solid = [b for b in scene.buildings if b.mesh]
    missing = [b for b in scene.buildings if not b.mesh]
    reviewed_path = ROOT / "config/reviewed_facades.csv"
    reviewed = load_reviewed(reviewed_path)
    if unknown := set(reviewed) - {b.record["id"] for b in solid}:
        raise SystemExit(f"{reviewed_path.name} names buildings that are not in the scene: {sorted(unknown)}")
    meshes, blocks = building_nodes(solid, terrain, images, ground, reviewed)
    patches = []
    for b in missing:
        c = np.array(b.outline.representative_point().coords)[0]
        height = float(terrain.sample(c[0], -c[1]))
        for corner in b.record["bounds"]:
            corner[1] = round(corner[1] + height, 2)
        patches.append(mesh_node(b.record["id"], triangulate(flat_faces(b.outline, height + MISSING_Y))))
    curb, markings = street_grids(roads, ground)
    lamps, glow = place_lamps(roads, curb, blocked, ground)
    sizes = {
        "buildings.glb": write_glb(output / "buildings.glb", meshes),
        "blocks.glb": write_glb(output / "blocks.glb", blocks),
        "context.glb": write_glb(
            output / "context.glb",
            [
                mesh_node("water", triangulate(flat_faces(water, water_level))),
                mesh_node("banks", triangulate(bank_walls(water, terrain, water_level, ground))),
                *([mesh_node("decks", triangulate([f for d in decks for f in deck_faces(d)]))] if decks else []),
                outline_node(scene.buildings, terrain),
                *patches,
            ],
        ),
        "streets.png": write_png(output / "streets.png", np.dstack([curb, water_mask(water, ground), glow])),
        "markings.png": write_png(output / "markings.png", markings),
        "blocked.png": write_png(output / "blocked.png", blocked.astype(np.uint8) * 255),
        **write_aerial(images, output),
    }
    # Heights in centimeters: the ground as drawn, then the ground as walked, which includes bridges.
    heights = np.stack([terrain.values, walk.values])
    (output / "heights.bin").write_bytes(np.rint(heights * 100).astype("<i2").tobytes())
    sizes["heights.bin"] = heights.size * 2
    lines = [
        [r["name"], np.asarray(line.coords)[:, :2].dot(np.diag([1, -1])).round(1).tolist()]
        for r in roads
        if r["name"]
        for line in shapely.get_parts(r["line"])
        if line.geom_type == "LineString"
    ]
    street_level = json.dumps({**trees, "lamps": lamps, "streets": lines}, separators=(",", ":"))
    (output / "street-level.json").write_text(street_level)
    sizes["street-level.json"] = len(street_level.encode())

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
    inputs += [m["sha256"].encode() for m in (terrain_meta, trees_meta, *aerial_meta)] + [reviewed_path.read_bytes()]
    build_id = hashlib.sha256(b"\0".join(inputs)).hexdigest()[:12]

    source = config["buildings"]
    quality = {
        "build_id": build_id,
        **scene.quality,
        "landmarks": landmarks,
        "context": {
            s["config"]["id"]: {"read": s["features_read"], "used": s["features_used"]} for s in context_sources
        }
        | {config["trees"]["id"]: {k: trees_meta[k] for k in ("read", "used", "dropped")}},
        "facades": {
            basis: sum(b.record["facade"]["basis"] == basis for b in solid) for basis in ("reviewed", "aerial", "size")
        },
        "unresolved": [
            "The city footprint and road services at webgis.providenceri.gov timed out, so city names, heights "
            "and demolition codes were not compared.",
            "Footprints can merge adjoining buildings into one feature, so a selection may cover several addresses.",
            "Street widths, markings, lamps, windows, storefronts and most wall materials are illustrative.",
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
                "ground_mode": "terrain",
                "ground_note": "Y is NAVD88 elevation. Buildings keep their surveyed base; where the ground "
                "falls below it, plain walls extend down.",
                "datum_note": "WGS84 and NAD83(2011) are treated as coincident, an offset of about 1 m.",
            },
            "sources": [
                {"id": source["source_id"], "role": "buildings", **describe(source), "provenance": archive},
                *(
                    {"id": s["config"]["id"], "role": s["config"]["kind"], **describe(s["config"])}
                    | {"provenance": s["meta"]}
                    for s in context_sources
                ),
                *(
                    {"id": config[role]["id"], "role": role, **describe(config[role]), "provenance": meta}
                    for role, meta in (("aerial", aerial_meta), ("terrain", terrain_meta), ("trees", trees_meta))
                ),
            ],
            "terrain": {"step_m": terrain.step, "columns": terrain.values.shape[1], "rows": terrain.values.shape[0]},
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
            "walk": config["walk"],
        },
    )
    print(json.dumps({"build_id": build_id, "sizes": sizes, "sources": scene.quality["sources"]}, indent=1))


if __name__ == "__main__":
    build(sys.argv[1])
