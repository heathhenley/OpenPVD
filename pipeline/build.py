"""`make data`: build the static city from cached sources.

The city is cut into square tiles. Each tile's folder holds everything seen up close, and overview.glb holds a
light version of the whole city, which the viewer shows wherever no tile is loaded.
"""

import gc
import gzip
import hashlib
import json
import math
import multiprocessing
import os
import shutil
import sys
from dataclasses import dataclass, replace
from pathlib import Path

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
    fetch_cached,
    geodatabase,
    load_config,
    read_layer,
    scene_origin,
    write_json,
)
from .facades import (
    COLOR_PAD_M,
    LEAN_PAD_M,
    LEAN_STEP_PX,
    TANK,
    Aerial,
    facade_for,
    is_house,
    is_tank,
    lean_scores,
    load_reviewed,
    photo_lean,
    texture_coordinates,
    wall_colors,
    write_aerial,
)
from .geometry import FT_US, flat_faces, merge, polygons_of, ring_arrays, triangulate
from .glb import LINES, write_glb
from .ground import (
    PAD_M,
    STEP_M,
    STREET_STEP_M,
    UNDER_DECK,
    UNDER_DECK_M,
    Decks,
    Grid,
    bank_walls,
    bridge_decks,
    deck_faces,
    grade_streets,
    load_terrain,
    place_lamps,
    plant_beside_streets,
    raise_banks,
    skirt,
    sort_levels,
    street_grids,
    walkable,
    water_bodies,
    water_mask,
)
from .lidar import NONE, find_trees, load_lidar
from .scene import OUTSIDE, Building, Scene, assemble
from .walls import INSET_M, has_eaves, move_walls

MISSING_Y, OUTLINE_Y = 0.3, 0.4  # above the ground
MARGIN_M = 50.0  # fine terrain and LiDAR kept around the outermost tiles
DOWNTOWN = (-200.0, 50.0, 480.0)  # X, Z and radius of the area where every street has shops
TALL_M = 20.0  # buildings above this keep their real shape in the distance
FAR_DETAIL_M, FAR_STEP_M = 0.7, 1 / 32
STREET_LOOK_M = 30.0  # how far a street looks for houses, and a building for a busy street
SHOP_REACH_M = 14.0


def city_boundary(source: dict, origin, crs: str) -> tuple:
    """The city as a planar shape in local (X, -Z)."""
    params = {"f": "geojson", "where": f"NAME='{source['name']}'", "outFields": "*", "outSR": 4326}
    path, meta = fetch_cached(f"{source['id']}/boundary.geojson", source["url"], params, "json")
    parts = [shapely.make_valid(shape(f["geometry"])) for f in json.loads(path.read_text())["features"]]
    if not parts:
        raise SystemExit(f"{source['url']} has no {source['name']}")
    forward = pyproj.Transformer.from_crs("EPSG:4326", crs, always_xy=True)

    def local(c):
        return (np.column_stack(forward.transform(c[:, 0], c[:, 1])) - np.array(origin)) * FT_US

    return shapely.union_all(shapely.transform(parts, local), grid_size=0.001), meta


def load_buildings(config: dict, city, origin) -> tuple[list[dict], list[dict], dict]:
    source = config["buildings"]
    west, south, east, north = np.array(city.bounds) / FT_US + np.tile(origin, 2)
    archive, provenance = geodatabase(config)
    layers = [source["mesh_layer"], source["footprint_layer"]]
    bounds = [float(v) for v in (west, south, east, north)]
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


def street_name(words: str | None) -> str | None:
    """The source shouts, and writes routes as USHY 6 and STHY 10."""
    text = (words or "").replace("I - ", "I-").replace("USHY", "US").replace("STHY", "Route")
    return " ".join(w if any(c.isdigit() for c in w) or w == "US" else w.capitalize() for w in text.split()) or None


def load_context(config: dict, origin, clip) -> tuple:
    """Water and streets in local (X, -Z), GeoJSON features and per-source provenance."""
    wkid = pyproj.CRS(config["crs"]["horizontal"]).to_epsg()
    query = np.array(clip.bounds) / FT_US + np.tile(origin, 2)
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
                *widths, sidewalk = config["road_width_m"].get(str(kind), config["road_width_m"]["default"])
                name, width = street_name(p["fullname"]), widths[one_way]
                footway = kind in source["footway_classes"]
                roads.append(
                    {
                        "line": piece,
                        "name": name,
                        "width": width,
                        "sidewalk": sidewalk,
                        "footway": footway,
                        "two_way": not one_way,
                        "highway": kind in config["streets"]["highway_classes"],
                        "shopping": kind in config["streets"]["shopping_classes"],
                        "major": True,
                    }
                )
                label = {"name": name, "illustrative_width_m": width, "footway": footway}
            else:
                water.append(piece)
                label = {"name": p.get("NAME")}
            features.append(
                {"kind": source["kind"], "source": source["id"], "objectid": p["OBJECTID"], **label, "local": piece}
            )
        sources.append({"meta": meta, "config": source, "features_used": used, "features_read": len(rows)})
    return shapely.union_all(water, grid_size=0.001).intersection(clip), roads, features, sources


def note_houses(roads: list[dict], buildings: list[Building], sidewalk: float) -> None:
    """Only streets among larger buildings, and main roads, get wide sidewalks and paint, in place."""
    tree = shapely.STRtree([b.outline for b in buildings])
    house = np.array([is_house(b.record["height_m"], b.outline.area) for b in buildings])
    for road in roads:
        if road["highway"] or road["footway"]:
            continue
        near = tree.query(road["line"], predicate="dwithin", distance=STREET_LOOK_M)
        if not len(near) or house[near].mean() > 0.5:
            road["sidewalk"] = min(road["sidewalk"], sidewalk)
            road["major"] = road["shopping"]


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


def mesh_node(name: str, mesh, **attributes) -> dict:
    return {"id": name, "positions": mesh.positions, "normals": mesh.normals, "indices": mesh.indices, **attributes}


def join_nodes(name: str, parts: list[tuple[int, dict]]) -> dict:
    """One mesh for many buildings, so the viewer draws them in one call.

    `parts` in the result lists [building, first index, index count], which is how a click finds its building.
    """
    start, first, ranges = 0, 0, []
    indices = []
    for number, node in parts:
        indices.append(node["indices"] + start)
        ranges.append([number, first, node["indices"].size])
        start += len(node["positions"])
        first += node["indices"].size
    joined = {k: np.concatenate([n[k] for _, n in parts]) for k in parts[0][1] if k not in ("id", "indices")}
    return {"id": name, "indices": np.concatenate(indices), "extras": {"parts": ranges}, **joined}


def lift(mesh, height: float):
    return replace(mesh, positions=mesh.positions + [0, height, 0])


def far_mesh(b: Building, base: float, terrain: Grid) -> dict:
    """A building for the distance: its real shape when tall, otherwise its outline at average height."""
    if b.record["height_m"] > TALL_M:
        mesh = lift(b.mesh, base)
        keep = mesh.normals[mesh.indices[:, 0], 1] > -0.3
        positions, indices = np.unique(mesh.positions[mesh.indices[keep]].reshape(-1, 3).round(2), axis=0, return_inverse=True)
        return {"id": "", "positions": positions, "indices": indices.reshape(-1, 3)}
    outline = b.outline.simplify(FAR_DETAIL_M)
    top = base + min(abs(b.mesh.volume()) / max(b.outline.area, 1), b.record["height_m"])
    positions, indices, start = [], [], 0
    for polygon in polygons_of(outline) or polygons_of(b.outline):
        polygon = shapely.geometry.polygon.orient(polygon)
        roof = triangulate(flat_faces(polygon, top))
        positions.append(roof.positions)
        indices.append(roof.indices + start)
        start += len(roof.positions)
        for ring in ring_arrays(polygon):
            n = len(ring) - 1
            low = min(base, float(terrain.sample(ring[:, 0], -ring[:, 1]).min())) - 1
            positions += [np.column_stack([ring[:n, 0], np.full(n, y), -ring[:n, 1]]) for y in (low, top)]
            a, c = np.arange(n) + start, (np.arange(n) + 1) % n + start
            indices += [np.column_stack([a, c, c + n]), np.column_stack([a, c + n, a + n])]
            start += 2 * n
    return {"id": "", "positions": np.concatenate(positions), "indices": np.concatenate(indices)}


def write_png(path, pixels: np.ndarray) -> int:
    Image.fromarray(pixels).save(path, optimize=True)
    return path.stat().st_size


def write_small_json(path, value) -> int:
    path.write_text(json.dumps(value, separators=(",", ":"), ensure_ascii=False))
    return path.stat().st_size


@dataclass
class City:
    """Everything the tiles share. Worker processes inherit it, so nothing large is copied between them."""

    tile_m: float
    extent: tuple
    buildings: list[Building]
    members: dict[tuple[int, int], np.ndarray]  # buildings centered in each tile
    outlines: shapely.STRtree
    centers: np.ndarray
    busy: np.ndarray  # buildings on shopping streets
    reviewed: dict
    terrain: Grid
    water: object
    decks: Decks
    roads: list[dict]
    road_tree: shapely.STRtree
    tops: np.ndarray
    aerial: Aerial
    output: Path
    scores: np.ndarray | None = None

    def box(self, tile: tuple[int, int], pad: float = 0.0) -> tuple[float, float, float, float]:
        i, j = tile
        return i * self.tile_m - pad, j * self.tile_m - pad, (i + 1) * self.tile_m + pad, (j + 1) * self.tile_m + pad


CITY: City


def planar(rectangle):
    west, north, east, south = rectangle
    return shapely.box(west, -south, east, -north)


def score_tile(tile: tuple[int, int]) -> np.ndarray:
    box = CITY.box(tile, LEAN_PAD_M)
    meshes = [CITY.buildings[i].mesh for i in CITY.members[tile] if CITY.buildings[i].mesh]
    if not meshes:
        return lean_scores([], np.zeros((2, 2), np.uint8), 0, 0, 1)
    gray = CITY.aerial.crop(box, LEAN_STEP_PX, "L")
    return lean_scores(meshes, gray, box[0], box[1], CITY.aerial.pixel * LEAN_STEP_PX)


def inset_walls(b: Building, center: np.ndarray):
    """move_walls for the houses it was measured on. Returns (whether it applies, its result or None)."""
    if not has_eaves(b.record, b.outline.area) or np.hypot(*(center - DOWNTOWN[:2])) < DOWNTOWN[2]:
        return False, None
    try:
        return True, move_walls(b.outline, b.mesh)
    except (ValueError, shapely.errors.GEOSException):  # odd shapes keep the source's walls
        return True, None


def tile_buildings(tile: tuple[int, int], folder: Path) -> tuple[list[dict], list, int, dict]:
    """Write a tile's buildings, and again with house walls moved in where any were.

    Returns their records, their distant shapes, the bytes written and which houses changed.
    """
    city, terrain = CITY, CITY.terrain
    members = [city.buildings[i] for i in city.members[tile]]
    if not members:
        return [], [], 0, {"bytes": 0, "moved": 0, "unchanged": []}
    solid = [(n, i, city.buildings[i]) for n, i in enumerate(city.members[tile]) if city.buildings[i].mesh]
    meshes, blocks, far, patches = {}, [], [], []
    inset, moved, unchanged = [], 0, []
    if solid:
        lean = photo_lean(city.scores, city.centers, np.array([i for _, i, _ in solid]))
        box = city.box(tile, COLOR_PAD_M)
        colors = wall_colors([b.mesh for *_, b in solid], lean, city.aerial.crop(box), box[0], box[1], city.aerial.pixel)
        for (n, i, b), shift, color in zip(solid, lean, colors):
            r = b.record
            base = r["base_elevation_m"]
            if base is None:
                center = b.outline.representative_point()
                base = float(terrain.sample(center.x, -center.y))
            r["bounds"] = [[v[0], round(v[1] + base, 2), v[2]] for v in r["bounds"]]
            tank = is_tank(b.outline) and r["id"] not in city.reviewed
            r["facade"] = dict(TANK) if tank else facade_for(r, b.outline.area, color, city.reviewed, bool(city.busy[i]))

            def dressed(mesh, outline, trim=None):
                mesh = merge(lift(mesh, base), triangulate(skirt(outline, base, terrain)))
                house = is_house(r["height_m"], b.outline.area)
                uv, info = texture_coordinates(mesh, r["height_m"], base, shift, house, not tank)
                if trim:
                    trim = lift(trim, base)
                    plain = texture_coordinates(trim, r["height_m"], base, shift, house, windows=False)
                    uv, info = np.concatenate([uv, plain[0]]), np.concatenate([info, plain[1]])
                    mesh = merge(mesh, trim)
                info = np.column_stack([info[:, 0] * 100, info[:, 1], np.full(len(uv), n), np.zeros(len(uv))])
                return mesh_node("", mesh, uvs=uv, info=info)

            node = dressed(b.mesh, b.outline)
            meshes.setdefault(r["geometry"], []).append((n, node))
            if r["geometry"] == "native_mesh":
                applies, result = inset_walls(b, city.centers[i])
                inset.append((n, dressed(*result) if result else node))
                moved += result is not None
                if applies and result is None:
                    unchanged.append(r["id"])
            if b.block:
                blocks.append((n, mesh_node("", lift(b.block, base))))
            far.append((n, far_mesh(b, base, terrain)))
    for n, b in enumerate(members):
        if b.mesh:
            continue
        c = np.array(b.outline.representative_point().coords)[0]
        height = float(terrain.sample(c[0], -c[1]))
        for corner in b.record["bounds"]:
            corner[1] = round(corner[1] + height, 2)
        patches.append((n, mesh_node("", triangulate(flat_faces(b.outline, height + MISSING_Y)))))
    nodes = [join_nodes(kind, parts) for kind, parts in sorted(meshes.items())]
    nodes += [join_nodes(kind, parts) for kind, parts in (("block", blocks), ("outline_only", patches)) if parts]
    size = write_glb(folder / "buildings.glb", [*nodes, outline_node(members, terrain)])
    extra = 0
    if moved:
        # The viewer unpacks this file itself. Plain, these files would take the site past GitHub Pages' 1 GB limit.
        plain = folder / "inset.glb"
        write_glb(plain, [join_nodes("inset", inset)])
        extra = (folder / "inset.bin").write_bytes(gzip.compress(plain.read_bytes(), mtime=0))
        plain.unlink()
    return [b.record for b in members], far, size, {"bytes": extra, "moved": moved, "unchanged": unchanged}


def build_tile(tile: tuple[int, int]) -> dict:
    """Write one tile's folder. Returns its building records and its part of the overview."""
    city, terrain = CITY, CITY.terrain
    folder = city.output / "tiles" / "{}_{}".format(*tile)
    folder.mkdir(parents=True)
    box, padded = city.box(tile), city.box(tile, PAD_M)
    west, north, east, south = box
    around = planar(padded)
    records, far, size, inset = tile_buildings(tile, folder)

    # Ground
    decks = city.decks if city.decks.outline.intersects(around) else None
    near = [city.buildings[i].outline for i in city.outlines.query(around)]
    footprints = shapely.union_all(near, grid_size=0.001)
    water = shapely.intersection(city.water, around)
    blocked = walkable(terrain.crop(padded), decks, footprints, water)
    roads = [city.roads[i] for i in sorted(city.road_tree.query(around))]
    curb, markings = street_grids(roads, padded)
    lamps, glow = place_lamps(roads, curb, blocked, padded)
    wet = water_mask(water, padded)
    if decks:
        x, z = np.meshgrid(*(start + (np.arange(n) + 0.5) * STREET_STEP_M for start, n in zip(padded, curb.shape[::-1])))
        on = shapely.contains_xy(decks.outline, x, -z)
        # A deck shows only the paint of the roads on it.
        curb_above, markings_above = street_grids([r for r in roads if r["on_deck"]], padded)
        curb = np.where(on, curb_above, curb)
        markings = np.where(on[..., None], markings_above, markings)
        on[on] = decks.sample(x[on], z[on]) - terrain.sample(x[on], z[on]) > UNDER_DECK_M
        wet = np.where(on, np.maximum(wet, UNDER_DECK), wet)
    trim = slice(round(PAD_M / STREET_STEP_M), -round(PAD_M / STREET_STEP_M))
    size += write_png(folder / "streets.png", np.dstack([curb, wet, glow])[trim, trim])
    size += write_png(folder / "markings.png", markings[trim, trim])
    trim = slice(round(PAD_M), -round(PAD_M) - 1)
    size += write_png(folder / "blocked.png", blocked[trim, trim].astype(np.uint8) * 255)
    # Heights in centimeters with one extra point on each side: the ground, then the decks above it.
    edge = city.box(tile, STEP_M)
    above = np.nan_to_num(city.decks.heights.crop(edge).values * 100, nan=NONE)
    heights = np.rint([terrain.crop(edge).values * 100, above]).astype("<i2")
    (folder / "heights.bin").write_bytes(heights.tobytes())
    size += heights.nbytes

    # Trees, on the grid of LiDAR points
    row, column = round(padded[1] - city.extent[1]), round(padded[0] - city.extent[0])
    side = round(city.tile_m + 2 * PAD_M)
    x, z = np.meshgrid(padded[0] + np.arange(side) + 0.5, padded[1] + np.arange(side) + 0.5)
    covered = shapely.contains_xy(footprints.buffer(1.2), x, -z)
    if decks:
        covered |= shapely.contains_xy(shapely.intersection(decks.outline, around).buffer(1.5), x, -z)
    trees = find_trees(city.tops[row : row + side, column : column + side], terrain.sample(x, z), covered)
    trees[:, :2] += np.array(padded[:2]) + 0.5
    trees = plant_beside_streets(trees, curb, blocked, padded)
    mine = lambda p: west <= p[0] < east and north <= p[1] < south  # noqa: E731
    lines = [
        [r["name"], np.asarray(line.coords)[:, :2].dot(np.diag([1, -1])).round(1).tolist()]
        for r in roads
        if r["name"]
        for line in shapely.get_parts(shapely.intersection(r["line"], around))
        if line.geom_type == "LineString"
    ]
    street_level = {
        "trees": [[round(float(v), 1) for v in t] for t in trees if mine(t)],
        "lamps": [p for p in lamps if mine(p)],
        "streets": lines,
    }
    size += write_small_json(folder / "street-level.json", street_level)
    size += write_small_json(folder / "features.json", records)
    size += write_aerial(Image.fromarray(city.aerial.crop(box)), folder)
    counts = {k: len(street_level[k]) for k in ("trees", "lamps")}
    return {"key": folder.name, "records": records, "far": far, "bytes": size, "inset": inset, **counts}


# Average wall color of each painted material, for buildings seen from afar.
WALL_TONES = {"brick": "#8a5a49", "wood": "#cfcabd", "stucco": "#c4b8a4", "stone": "#aca596", "metal": "#8f9498", "glass": "#6f7f88"}


def linear_bytes(color: str) -> list[int]:
    """sRGB hex to linear RGBA bytes, which is what vertex colors mean in glTF."""
    return [round((int(color[i : i + 2], 16) / 255) ** 2.2 * 255) for i in (1, 3, 5)] + [255]


def write_overview(output: Path, city: City, results: list[dict], bodies, wide_terrain: Grid) -> dict[str, int]:
    """The whole city in light form, plus the water and bridges, which look the same at every distance."""
    nodes = [
        mesh_node("water", triangulate([f for b in bodies for f in flat_faces(b.outline, b.level)])),
        mesh_node("banks", triangulate([f for b in bodies for f in bank_walls(b.outline, city.terrain, b.level)])),
        mesh_node("decks", triangulate(deck_faces(city.decks, city.terrain))),
    ]
    for result in results:
        parts = []
        for n, node in result["far"]:
            facade = result["records"][n]["facade"]
            color = linear_bytes(facade["color"] or WALL_TONES[facade["material"]])
            parts.append((n, {**node, "colors": np.tile(color, (len(node["positions"]), 1))}))
        if parts:
            nodes.append({**join_nodes(result["key"], parts), "step": FAR_STEP_M})
    sizes = {"overview.glb": write_glb(output / "overview.glb", nodes)}
    # The fine terrain, whose riverbanks are already raised, replaces the coarse one inside the city.
    x, z = wide_terrain.points()
    west, north, east, south = city.extent
    inside = (x >= west) & (x <= east) & (z >= north) & (z <= south)
    wide_terrain.values[inside] = city.terrain.sample(x[inside], z[inside])
    (output / "ground.bin").write_bytes(np.rint(wide_terrain.values * 100).astype("<i2").tobytes())
    sizes["ground.bin"] = wide_terrain.values.size * 2
    photo = Image.open(city.aerial.wide_path).convert("RGB")
    for name, shrink in (("wide.jpg", 1), ("wide-lite.jpg", 2)):
        photo.resize((photo.width // shrink, photo.height // shrink), Image.LANCZOS).save(
            output / name, quality=80, optimize=True, progressive=True
        )
        sizes[name] = (output / name).stat().st_size
    sizes["wide-water.png"] = write_png(output / "wide-water.png", water_mask(city.water, wide_terrain.extent, photo.size))
    return sizes


def build(area: str, only: tuple[str, ...] = ()) -> None:
    """Build the city, or only the named tiles, such as -3_4, for a quick look at a change."""
    global CITY
    config = load_config(area)
    origin, crs, tile_m = scene_origin(config), config["crs"]["horizontal"], config["area"]["tile_m"]
    boundary, boundary_meta = city_boundary(config["boundary"], origin, crs)
    workers = min(4, os.cpu_count() or 1)
    fork = multiprocessing.get_context("fork")
    log = lambda text: print(text, flush=True)  # noqa: E731
    log("Reading buildings")
    meshes, footprints, archive = load_buildings(config, boundary, origin)
    with fork.Pool(workers) as pool:
        scene = assemble(meshes, footprints, origin, boundary, config, lambda f, jobs: pool.imap(f, jobs, 64))
    del meshes, footprints
    buildings = scene.buildings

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
    reviewed_path = ROOT / "config/reviewed_facades.csv"
    reviewed = load_reviewed(reviewed_path)
    if unknown := set(reviewed) - {b.record["id"] for b in buildings if b.mesh}:
        raise SystemExit(f"{reviewed_path.name} names buildings that are not in the city: {sorted(unknown)}")

    # Tiles hold the buildings centered in them, and cover the whole city.
    centers = np.array([np.mean(b.record["bounds"], axis=0)[[0, 2]] for b in buildings])
    members: dict = {}
    for i, cell in enumerate(np.floor(centers / tile_m).astype(int).tolist()):
        members.setdefault(tuple(cell), []).append(i)
    x0, y0, x1, y1 = np.array(boundary.bounds) / tile_m
    grid = [(i, j) for i in range(math.floor(x0), math.ceil(x1)) for j in range(math.floor(-y1), math.ceil(-y0))]
    boxes = shapely.box(*(np.array([[i, -j - 1, i + 1, -j] for i, j in grid]).T * tile_m))
    tiles = sorted({t for t, meets in zip(grid, shapely.intersects(boundary, boxes)) if meets} | set(members))
    corner = np.array(tiles)
    low, high = corner.min(axis=0) * tile_m - MARGIN_M, (corner.max(axis=0) + 1) * tile_m + MARGIN_M
    extent = (*low.tolist(), *high.tolist())
    around = config["area"]["surroundings_m"] - MARGIN_M
    wide_extent = (extent[0] - around, extent[1] - around, extent[2] + around, extent[3] + around)

    if only:
        tiles = [t for t in tiles if "{}_{}".format(*t) in only]
    log(f"{len(buildings)} buildings in {len(tiles)} tiles. Reading streets, terrain, LiDAR and photos")
    water, roads, context, context_sources = load_context(config, origin, planar(wide_extent))
    terrain, wide_terrain, terrain_meta = load_terrain(config["terrain"], origin, extent, wide_extent)
    tops, bridges, lidar_meta = load_lidar(config["lidar"], origin, crs, extent, workers)
    aerial = Aerial(config["aerial"], origin, tiles, tile_m, wide_extent)

    log("Shaping the ground")
    bodies = water_bodies(water, terrain, wide_terrain)
    for body in bodies:
        if body.tidal:
            raise_banks(terrain.around(body.outline, 20), body.outline)
    decks = bridge_decks(bridges, extent)
    outlines = shapely.STRtree([b.outline for b in buildings])
    note_houses(roads, buildings, config["streets"]["house_sidewalk_m"])
    busy = np.zeros(len(buildings), bool)
    for road in roads:
        if road["shopping"]:
            busy[outlines.query(road["line"], "dwithin", road["width"] / 2 + SHOP_REACH_M)] = True
    busy[np.hypot(*(centers - DOWNTOWN[:2]).T) < DOWNTOWN[2]] = True
    grade_streets(terrain, roads, decks)
    roads = sort_levels(roads, decks, terrain)

    output = ROOT / f"web/public/data/{area}"
    shutil.rmtree(output, ignore_errors=True)
    output.mkdir(parents=True)
    CITY = city = City(
        tile_m=tile_m,
        extent=extent,
        buildings=buildings,
        members={t: np.array(members.get(t, []), int) for t in tiles},
        outlines=outlines,
        centers=centers,
        busy=busy,
        reviewed=reviewed,
        terrain=terrain,
        water=water,
        decks=decks,
        roads=roads,
        road_tree=shapely.STRtree([r["line"] for r in roads]),
        tops=tops,
        aerial=aerial,
        output=output,
    )
    del bridges
    # Worker processes share this memory until something writes to it, and garbage collection writes to every object.
    gc.collect()
    gc.freeze()
    log("Lining up the photo")
    has_mesh = np.array([b.mesh is not None for b in buildings])
    with fork.Pool(workers) as pool:
        for tile, own in zip(tiles, pool.imap(score_tile, tiles)):
            if city.scores is None:
                city.scores = np.zeros((len(buildings), *own.shape[1:]), np.float32)
            city.scores[city.members[tile][has_mesh[city.members[tile]]]] = own
    results = []
    with fork.Pool(workers, maxtasksperchild=4) as pool:
        for result in pool.imap(build_tile, tiles):
            results.append(result)
            if len(results) % 20 == 0:
                log(f"Wrote {len(results)} of {len(tiles)} tiles")
    # Tiles were built in other processes, so only their results carry the finished records.
    records = [r for result in results for r in result["records"]]
    sizes = write_overview(output, city, results, bodies, wide_terrain)
    prefix = f"{config['buildings']['source_id']}-"
    index = {r["key"]: [f["id"].removeprefix(prefix) for f in r["records"]] for r in results}
    sizes["index.json"] = write_small_json(output / "index.json", {"prefix": prefix, "tiles": index})

    features = [
        {"type": "Feature", "properties": {"kind": "footprint", "id": b.record["id"]}, "geometry": to_wgs84(b.outline)}
        for b in buildings
    ]
    for item in context:
        piece = item.pop("local")
        features.append({"type": "Feature", "properties": item, "geometry": to_wgs84(piece)})
    write_small_json(WORK / f"{area}-context.geojson", {"type": "FeatureCollection", "features": features})

    code = [p.read_bytes() for p in sorted((ROOT / "pipeline").glob("*.py"))]
    inputs = [json.dumps(config, sort_keys=True).encode(), str(archive["sha256"]).encode(), *code]
    inputs += [s["meta"]["sha256"].encode() for s in context_sources]
    inputs += [m["sha256"].encode() for m in (boundary_meta, lidar_meta, *terrain_meta, *aerial.meta)]
    build_id = hashlib.sha256(b"\0".join([*inputs, reviewed_path.read_bytes()])).hexdigest()[:12]

    source = config["buildings"]
    walls = [r["facade"] for r in records if "facade" in r]
    quality = {
        "build_id": build_id,
        **scene.quality,
        "landmarks": landmarks,
        "context": {
            s["config"]["id"]: {"read": s["features_read"], "used": s["features_used"]} for s in context_sources
        },
        "ground": {
            "water_bodies": len(bodies),
            "tidal": sum(b.tidal for b in bodies),
            "decks": len(polygons_of(decks.outline)),
            "deck_area_m2": round(decks.outline.area),
            "trees": sum(r["trees"] for r in results),
            "lamps_invented": sum(r["lamps"] for r in results),
        },
        "facades": {basis: sum(f["basis"] == basis for f in walls) for basis in ("reviewed", "aerial", "size")},
        "walls_moved_in": {
            "inset_m": INSET_M,
            "houses": sum(r["inset"]["moved"] for r in results),
            "kept_source_walls": sorted(i for r in results for i in r["inset"]["unchanged"]),
        },
        "unresolved": [
            "The city footprint and road services at webgis.providenceri.gov timed out, so city names, heights "
            "and demolition codes were not compared.",
            "Footprints can merge adjoining buildings into one feature, so a selection may cover several addresses.",
            "Street widths, markings, lamps, windows, storefronts and most wall materials and house colors are "
            "illustrative.",
        ],
    }
    # The archive covers neighboring towns too. Their buildings are counted, not listed.
    listed = [e for e in scene.quality["excluded"] if e["reason"] != OUTSIDE]
    quality |= {"excluded": listed, "excluded_outside_the_city": len(scene.quality["excluded"]) - len(listed)}
    write_json(ROOT / f"reports/{area}-quality.json", quality)

    describe = lambda c: {k: c[k] for k in ("title", "vintage", "page", "credit", "terms")}  # noqa: E731
    summary = lambda metas: {"files": len(metas), "acquired": max(m["acquired"] for m in metas)}  # noqa: E731
    write_json(
        output / "manifest.json",
        {
            "schema_version": 2,
            "build_id": build_id,
            "area": config["area"]["id"],
            "title": config["area"]["title"],
            "data_kind": "real",
            "tiles": {
                "size_m": tile_m,
                "step_m": STEP_M,
                "bytes": sum(r["bytes"] for r in results),
            },
            "inset": {
                "wall_m": INSET_M,
                "houses": sum(r["inset"]["moved"] for r in results),
                "bytes": sum(r["inset"]["bytes"] for r in results),
                "tiles": [r["key"] for r in results if r["inset"]["moved"]],
            },
            "wide": {
                "extent_m": list(wide_extent),
                "step_m": wide_terrain.step,
                "columns": wide_terrain.values.shape[1],
                "rows": wide_terrain.values.shape[0],
            },
            "coordinates": {
                "horizontal": crs,
                "vertical": config["crs"]["vertical"],
                "origin_ftus": [round(o, 6) for o in origin],
                "meters_per_unit": FT_US,
                "axes": "Right-handed, meters. +X east, +Y up, -Z north.",
                "ground_note": "Y is NAVD88 elevation. Buildings keep their surveyed base; where the ground "
                "falls below it, plain walls extend down.",
                "datum_note": "WGS84 and NAD83(2011) are treated as coincident, an offset of about 1 m.",
            },
            "looks": sorted({(f["material"], f["tone"]) for f in walls}),
            "sources": [
                {"id": source["source_id"], "role": "buildings", **describe(source), "provenance": archive},
                *(
                    {"id": s["config"]["id"], "role": s["config"]["kind"], **describe(s["config"])}
                    | {"provenance": s["meta"]}
                    for s in context_sources
                ),
                *(
                    {"id": config[role]["id"], "role": role, **describe(config[role]), "provenance": summary(metas)}
                    for role, metas in (
                        ("aerial", aerial.meta),
                        ("terrain", terrain_meta),
                        ("lidar", [lidar_meta]),
                        ("boundary", [boundary_meta]),
                    )
                ),
            ],
            "names_source": config["landmarks"]["source"],
            "assets": {name: {"path": name, "bytes": size} for name, size in sizes.items()},
            "counts": {
                "buildings": len(records),
                **{k: sum(r["geometry"] == k for r in records) for k in ("native_mesh", "extrusion", "outline_only")},
                "comparable": scene.quality["comparison"]["comparable_buildings"],
            },
            "camera": config["camera"],
            "walk": config["walk"],
        },
    )
    shown = {k: quality[k] for k in ("sources", "ground", "facades")}
    tiles_mb = round(sum(r["bytes"] for r in results) / 1e6)
    log(json.dumps({"build_id": build_id, "sizes": sizes, "tiles_mb": tiles_mb, **shown}, indent=1))


if __name__ == "__main__":
    build(sys.argv[1], tuple(sys.argv[2:]))
