"""Synthetic buildings, read by GDAL from tests/fixtures and run through the real pipeline.

Fixture coordinates are US survey feet around a study origin at (1000, 2000). Expected values are
worked out by hand from the shapes, in feet, and converted here.
"""

import gzip
import json
import struct
from pathlib import Path

import numpy as np
import pyproj
import pytest
import shapely

from pipeline.acquire import extract_layers, load_config, read_layer, scene_origin
from pipeline.build import far_mesh, join_nodes, mesh_node
from pipeline.facades import BLANK, ROOF, WALL, facade_for, is_tank, texture_coordinates
from pipeline.geometry import FT_US, extrude, to_local, triangulate
from pipeline.glb import write_glb
from pipeline.ground import (
    Grid,
    bridge_decks,
    grade_streets,
    plant_beside_streets,
    raise_banks,
    skirt,
    sort_levels,
    street_grids,
    walkable,
    water_bodies,
)
from pipeline.lidar import NONE, find_trees
from pipeline.records import building_of, describe_lot, field_cards, link_lots
from pipeline.scene import assemble
from pipeline.walls import has_eaves, move_walls

FIXTURES = Path(__file__).parent / "fixtures"
EVERYWHERE = (0.0, 0.0, 9999.0, 9999.0)
CONFIG = {"buildings": {"source_id": "test"}, "matching": {"min_iou": 0.80, "min_lead": 0.15}}


@pytest.fixture(scope="module")
def scene(tmp_path_factory):
    folder = tmp_path_factory.mktemp("fixtures")
    meshes = extract_layers(FIXTURES / "meshes.csv", ["meshes"], EVERYWHERE, folder / "m.sqlite")
    footprints = extract_layers(FIXTURES / "footprints.csv", ["footprints"], EVERYWHERE, folder / "f.sqlite")
    return assemble(
        read_layer(meshes, "meshes"), read_layer(footprints, "footprints", "bID"), (1000.0, 2000.0), shapely.box(-100, -100, 100, 100), CONFIG
    )


def get(scene, ident):
    return next(b for b in scene.buildings if b.record["id"] == ident)


def test_axes_and_units():
    feet = 1 / FT_US
    moved = to_local(np.array([[100 * feet, 0, 0], [0, 100 * feet, 0], [0, 0, 10 * feet]]), (0, 0), 0)
    np.testing.assert_allclose(moved, [[100, 0, 0], [0, 0, -100], [0, 10, 0]], atol=1e-9)


def test_projection_round_trip_across_the_city():
    config = load_config("providence")
    x, y = scene_origin(config)
    crs = config["crs"]["horizontal"]
    inverse = pyproj.Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    forward = pyproj.Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    for east, north in [(0, 0), (-5000, -5500), (-5000, 4300), (2800, -5500), (2800, 4300)]:
        px, py = x + east / FT_US, y + north / FT_US
        back = forward.transform(*inverse.transform(px, py))
        assert np.hypot(back[0] - px, back[1] - py) * FT_US < 0.1


def test_gable_keeps_walls_slopes_and_absolute_base(scene):
    gable = get(scene, "test-1")
    # 30 x 20 ft plan, 10 ft walls, ridge at 20 ft: 6000 + 3000 cubic feet.
    assert gable.mesh.volume() == pytest.approx(9000 * FT_US**3, rel=1e-6)
    assert gable.record["height_m"] == pytest.approx(20 * FT_US, abs=0.01)
    assert gable.record["base_elevation_m"] == pytest.approx(100 * FT_US, abs=0.01)
    assert gable.record["bounds"] == [[0, 0, -6.1], [9.14, 6.1, 0]]
    rise = np.unique(np.abs(gable.mesh.normals[:, 1]).round(4))
    np.testing.assert_allclose(rise, [0, 0.7071, 1])  # walls, 45 degree roof, floor


def test_house_walls_move_in_under_an_unchanged_roof(scene):
    gable = get(scene, "test-1")
    moved, _, trim = move_walls(gable.outline, gable.mesh)

    def surface(mesh, rise):
        """Triangles whose normal points up by rise, also as a planar union."""
        up = mesh.normals[mesh.indices[:, 0], 1]
        t = mesh.triangles()[np.abs(up - rise) < 0.01]
        return shapely.union_all(shapely.polygons(t[:, :, [0, 2]] * [1, -1]), grid_size=0.001), t

    (before, slopes), (after, same) = surface(gable.mesh, 0.7071), surface(moved, 0.7071)
    assert after.equals(before)
    np.testing.assert_allclose(np.unique(same.reshape(-1, 3), axis=0), np.unique(slopes.reshape(-1, 3), axis=0))
    # The trim hangs 0.18 m below the roof and nowhere wider than it.
    assert trim.positions[:, 1].min() == pytest.approx(10 * FT_US - 0.18, abs=0.001)
    assert np.ptp(trim.positions[:, 0]) == pytest.approx(30 * FT_US, abs=0.001)
    # On the ground the house is 0.4 m smaller on every side, and its 45 degree eaves meet the wall 0.4 m higher.
    feet = moved.positions[moved.positions[:, 1] < 0.01]
    np.testing.assert_allclose([feet.min(axis=0), feet.max(axis=0)], [[0.4, 0, -5.696], [8.744, 0, -0.4]], atol=0.001)
    south = moved.positions[(np.abs(moved.positions[:, 2] + 0.4) < 0.001) & (moved.positions[:, 0] > 0.3)]
    assert south[:, 1].max() == pytest.approx(10 * FT_US + 0.4, abs=0.025)  # tops stop up to 2 cm under the roof


def test_walls_stay_where_the_roof_would_hang_in_the_air(scene):
    gable = get(scene, "test-1")
    wing = shapely.box(9, 2, 12, 2.7)  # 0.7 m wide, so no wall is left under it
    assert move_walls(gable.outline.union(wing), gable.mesh) is None
    assert move_walls(shapely.box(0, 0, 30, 6), gable.mesh) is None  # most of this outline has no roof


def test_only_measured_kinds_of_house_get_eaves():
    house = {"geometry": "native_mesh", "height_m": 9.0, "roof_type": "slanted"}
    assert has_eaves(house, 120) and has_eaves({**house, "roof_type": "multiple horizontal"}, 120)
    assert not has_eaves({**house, "roof_type": "horizontal"}, 120)
    assert not has_eaves({**house, "height_m": 14.0}, 120)
    assert not has_eaves(house, 60) and not has_eaves(house, 330)


def test_courtyard_stays_open(scene):
    ring = get(scene, "test-2")
    assert ring.mesh.volume() == pytest.approx((1600 - 400) * 30 * FT_US**3, rel=1e-6)
    assert ring.mesh.roof_outline().area == pytest.approx(1200 * FT_US**2, rel=1e-3)
    assert ring.block.volume() == pytest.approx(ring.mesh.volume(), rel=1e-6)


def test_multipart_is_one_feature(scene):
    pair = get(scene, "test-3")
    assert pair.mesh.volume() == pytest.approx(2000 * FT_US**3, rel=1e-6)
    assert pair.block.volume() == pytest.approx(2000 * FT_US**3, rel=1e-6)


def test_inside_out_mesh_is_flipped(scene):
    box = get(scene, "test-4")
    assert box.mesh.volume() == pytest.approx(1000 * FT_US**3, rel=1e-6)
    assert scene.quality["geometry"]["inside_out_meshes_flipped"] == 1


def test_wrong_source_id_is_resolved_by_shape(scene):
    moved = get(scene, "test-5")
    assert moved.record["match"]["method"] == "spatial"
    assert moved.record["sources"][0]["id"] == 1
    assert "source_id_conflict" in moved.record["flags"]


def test_equal_candidates_stay_unmatched_but_the_mesh_is_kept(scene):
    unclear = get(scene, "test-mesh6")
    assert unclear.record["comparison_id"] is None
    assert unclear.block is None
    assert not {"test-61", "test-62"} & {b.record["id"] for b in scene.buildings}


def test_boundary_crosser_is_kept_whole(scene):
    crosser = get(scene, "test-7")
    assert crosser.record["crosses_boundary"]
    assert crosser.record["bounds"][1][0] == pytest.approx(350 * FT_US, abs=0.01)


def test_fallbacks_without_a_mesh(scene):
    unknown, extruded = get(scene, "test-30"), get(scene, "test-31")
    assert (unknown.record["geometry"], unknown.record["height_m"], unknown.mesh) == ("outline_only", None, None)
    assert extruded.record["geometry"] == "extrusion"
    assert extruded.mesh.volume() == pytest.approx(20 * 10 * FT_US**2 * 12, rel=1e-6)


def test_every_record_is_accounted_for(scene):
    assert scene.quality["sources"] == {
        "meshes": {"read": 9, "displayed": 7, "excluded": 1, "rejected": 1, "unmatched": 1},
        "footprints": {
            "read": 13,
            "linked_to_mesh": 6,
            "extruded": 1,
            "outline_only": 1,
            "excluded": 5,
            "rejected": 0,
        },
    }
    reasons = {r["id"]: r["reason"] for r in scene.quality["excluded"] if r["layer"] == "footprints"}
    assert reasons[20] == "duplicate of footprint 2"
    assert "covered by buildings" in reasons[32]


RIVER_SCENE = (-60.0, -60.0, 60.0, 60.0)  # west, north, east, south


STREET = {
    "name": "Main St",
    "width": 10.0,
    "sidewalk": 4.6,
    "footway": False,
    "two_way": True,
    "highway": False,
    "major": True,
    "line": shapely.LineString([(-60, 0), (60, 0)]),
}


def deck_points(x0, x1, z0, z1, height):
    """A raster of survey points on a level bridge, with one missing reading."""
    points = np.full((120, 120), NONE, np.int16)
    points[round(z0 + 60) : round(z1 + 60), round(x0 + 60) : round(x1 + 60)] = round(height * 100)
    points[60, 60] = NONE
    return points


def test_bridge_carries_walkers_over_the_river():
    """Street level is 5 m. A 20 m river at 0 m runs north to south, and a 14 m wide bridge crosses it."""
    x = np.arange(-60, 61, 2.0)
    terrain = Grid(-60, -60, 2.0, np.tile(np.where(np.abs(x) <= 10, 0.0, 5.0), (61, 1)))
    river = shapely.box(-10, -60, 10, 60)
    [body] = water_bodies(river, terrain, terrain)
    assert (body.level, body.tidal) == (0, True)
    raise_banks(terrain, river)
    np.testing.assert_allclose(terrain.values, 5)  # banks now reach over the water, with no slope
    decks = bridge_decks(deck_points(-12, 12, -7, 7, 5.2), RIVER_SCENE)
    building = shapely.box(20, 10, 30, 20)  # local (X, -Z), so it stands north of the street
    blocked = walkable(terrain, decks, building, river)
    at = lambda x, z: blocked[round(z + 60), round(x + 60)]  # noqa: E731
    assert decks.sample(0.3, 0) == pytest.approx(5.2, abs=0.01)  # across the missing reading
    assert np.isnan(decks.sample(0, 20))
    assert not at(0, 0) and not at(0, 6)
    assert at(0, 10) and at(0, -30)  # open water beside the bridge
    assert at(25, -15) and not at(25, 15)


def test_only_the_road_on_top_keeps_its_paint_on_an_overpass():
    """A highway climbs embankments to a bridge 6 m over a level street."""
    x, z = np.meshgrid(np.arange(-60, 61, 2.0), np.arange(-60, 61, 2.0))
    terrain = Grid(-60, -60, 2.0, np.where((np.abs(x) > 12) & (np.abs(z) < 12), 6.0, 0.0))
    decks = bridge_decks(deck_points(-13, 13, -8, 8, 6.0), RIVER_SCENE)
    above = {**STREET, "name": "I-95"}
    below = {**STREET, "name": "Broad St", "line": shapely.LineString([(0, -60), (0, 60)])}
    # The source may split a road on the bridge or under it, where neither piece touches the ground beside it.
    halves = [{**below, "line": shapely.LineString(p)} for p in ([(0, -60), (0, 2)], [(0, 2), (0, 60)])]
    middle = [{**above, "line": shapely.LineString(p)} for p in ([(-60, 0), (-9, 0)], [(-9, 0), (9, 0)], [(9, 0), (60, 0)])]
    split = sort_levels([*middle, *halves], decks, terrain)
    lengths = lambda name: sum(r["line"].length for r in split if r["name"] == name)  # noqa: E731
    assert (lengths("I-95"), lengths("Broad St")) == (pytest.approx(120), pytest.approx(120 - 18, abs=1))
    kept = {r["name"]: r["line"] for r in sort_levels([above, below], decks, terrain)}
    assert kept["I-95"].length == pytest.approx(120)
    assert not kept["Broad St"].intersects(shapely.Point(0, 0).buffer(5))
    assert kept["Broad St"].length == pytest.approx(120 - 18, abs=1)  # the deck and the meter around it


def test_grading_smooths_the_street_but_not_the_wall_beside_it():
    x, z = np.meshgrid(np.arange(-60, 61, 2.0), np.arange(-60, 61, 2.0))
    bumps = 0.15 * np.sin(x * 1.3) * np.cos(z * 1.1)
    terrain = Grid(-60, -60, 2.0, (0.05 * x + bumps + np.where(z > 12, 4.0, 0)).astype(np.float32))
    no_decks = bridge_decks(np.full((120, 120), NONE, np.int16), RIVER_SCENE)
    grade_streets(terrain, [STREET], no_decks)
    street = (np.abs(z) < 5) & (np.abs(x) < 40)
    assert np.abs(terrain.values - 0.05 * x)[street].max() < 0.04
    np.testing.assert_allclose(terrain.values[z > 12], (0.05 * x + bumps + 4)[z > 12], atol=1e-5)


def test_ponds_keep_their_own_level():
    x, _ = np.meshgrid(np.arange(-60, 61, 2.0), np.arange(-60, 61, 2.0))
    terrain = Grid(-60, -60, 2.0, np.where(np.abs(x) <= 10, 20.0, 21.0))
    [pond] = water_bodies(shapely.box(-10, -10, 10, 10), terrain, terrain)
    assert (pond.level, pond.tidal) == (20, False)


def test_trees_are_crowns_not_wires():
    y, x = np.mgrid[:60, :60]
    height = np.zeros((60, 60))
    for r, c, tall in ((20, 15, 12.0), (20, 40, 8.0)):
        away = np.hypot(y - r, x - c)
        height = np.maximum(height, np.where(away <= 3.2, tall - 0.4 * away, 0))
    height[45, :] = 9.0  # a wire
    height[50:56, 50:56] = 10.0  # a building
    ground = np.full((60, 60), 30.0)
    tops = np.where(height > 0, (ground + height) * 100, NONE).astype(np.int16)
    trees = find_trees(tops, ground, (y >= 50) & (x >= 50))
    np.testing.assert_allclose(trees[:, :3], [[15, 20, 12], [40, 20, 8]], atol=0.05)


def test_trees_stand_beside_the_street():
    curb, _ = street_grids([STREET], RIVER_SCENE)
    blocked = np.zeros((121, 121), bool)
    trees = np.array([[-30, 3.0, 9, 3], [-30, 9.0, 9, 3], [0, 0.0, 9, 1.5]])  # over the road, clear, mid-road
    planted = plant_beside_streets(trees, curb, blocked, RIVER_SCENE)
    assert len(planted) == 2
    assert planted[0, 1] == pytest.approx(5.75, abs=0.3)  # the curb is at z = 5
    np.testing.assert_allclose(planted[1], trees[1])


def test_street_grids_measure_curbs_and_crossings():
    street = STREET
    side = {**street, "name": "Side St", "width": 8.0, "line": shapely.LineString([(30, -60), (30, 60)])}
    curb, marks = street_grids([street, {**side, "two_way": False}], RIVER_SCENE)
    at = lambda grid, x, z: grid[int((z + 60) / 0.5), int((x + 60) / 0.5)] / 255  # noqa: E731
    assert at(curb, -30, 0) * 16 - 8 == pytest.approx(-5 + 0.25, abs=0.05)  # cell centers sit 0.25 m off
    assert at(curb, -30, 7) * 16 - 8 == pytest.approx(2.25, abs=0.05)
    assert at(marks[..., 0], -30, 3) * 16 - 8 == pytest.approx(-at(marks[..., 0], -30, -3.5) * 16 + 8, abs=0.1)
    assert at(marks[..., 1], 20, 0) * 8 == pytest.approx(5.75, abs=0.05)  # Side St's curb is at x = 26
    assert at(marks[..., 1], -30, 0) == 1
    assert (at(marks[..., 2], -30, 0), at(marks[..., 2], 30, -40)) == (1, 0)
    # A narrow sidewalk stretches the distance, so 2.3 m out reads as its 4.6 m edge. Quiet streets get no paint.
    quiet = [{**s, "major": False, "sidewalk": 2.3} for s in (street, side)]
    curb, marks = street_grids(quiet, RIVER_SCENE)
    assert at(curb, -30, 7.1) * 16 - 8 == pytest.approx(4.5, abs=0.1)
    assert at(marks[..., 1], 20, 0) == 1 and at(marks[..., 2], -30, 0) == 0


def test_windows_fill_walls_with_whole_bays_and_stories():
    # 13.5 x 27 m plan and 11.1 m tall, standing at 50 m: 5 and 10 bays of 2.7 m, 3 stories of 3.7 m.
    mesh = triangulate(extrude(shapely.box(0, 0, 13.5, 27), 11.1))
    mesh.positions[:, 1] += 50
    uv, info = texture_coordinates(mesh, 11.1, 50.0, (0.0, 0.0))
    walls = info[:, 1] == WALL
    for face in np.unique(mesh.face[walls]):
        spans = np.ptp(uv[mesh.face == face], axis=0)
        assert spans[0] in (pytest.approx(5), pytest.approx(10))
        assert spans[1] == pytest.approx(3)
    np.testing.assert_allclose(info[walls, 0], 3)
    roof = (mesh.normals[:, 1] > 0.9) & (info[:, 1] == ROOF)
    corner = roof & (mesh.positions[:, 0] > 13) & (mesh.positions[:, 2] < -26)
    np.testing.assert_allclose(uv[corner], [[13.5, -27]], atol=1e-9)  # northeast corner of the plan
    # Leaning 0.1 m east per meter of height moves the same corner 1.11 m.
    leaning, _ = texture_coordinates(mesh, 11.1, 50.0, (0.1, 0.0))
    np.testing.assert_allclose(leaning[corner], [[13.5 + 1.11, -27]], atol=1e-9)


def test_skirt_reaches_the_ground_only_where_it_falls_away():
    slope = Grid(-60, -60, 2.0, np.tile(np.linspace(0, 12, 61), (61, 1)))  # rises 0.1 m per meter east
    wall = triangulate(skirt(shapely.box(0, 0, 10, 10), 6.5, slope))
    assert wall.positions[:, 1].min() == pytest.approx(6 - 0.3)
    assert wall.positions[:, 1].max() == pytest.approx(6.5)
    assert wall.normals[wall.positions[:, 0] < 0.01][:, 0].min() == pytest.approx(-1)  # west wall faces west
    assert not np.any(wall.normals[:, 0] > 0.9)  # the uphill side needs none
    _, info = texture_coordinates(wall, 10, 6.5, (0, 0))
    assert (info[:, 1] == BLANK).all()


def test_wall_material_says_where_it_came_from():
    record = {"id": "test-1", "height_m": 30.0}
    review = {"material": "stone", "tone": "0", "color": "#cccccc", "shops": "no", "source": "Photo"}
    assert facade_for(record, 900, (150, 80, 60), {"test-1": review})["basis"] == "reviewed"
    red = facade_for(record, 900, (150, 80, 60), {})
    assert (red["material"], red["basis"], red["color"]) == ("brick", "aerial", "#96503c")
    assert facade_for(record, 900, (190, 185, 175), {})["material"] in ("stone", "stucco")
    assert facade_for(record, 900, None, {})["basis"] == "size"
    assert red["shops"] and not facade_for(record, 900, (150, 80, 60), {}, busy=False)["shops"]
    house = facade_for({**record, "height_m": 9.0}, 120, None, {})
    assert (house["material"], house["basis"], house["shops"]) == ("wood", "size", False)
    assert is_tank(shapely.Point(0, 0).buffer(12, quad_segs=3)) and not is_tank(shapely.box(0, 0, 20, 20))


def test_buildings_link_to_every_lot_they_stand_on():
    lots = np.array([shapely.box(0, 0, 20, 30), shapely.box(20, 0, 40, 30), shapely.box(40, 0, 60, 30)])
    outlines = np.array([
        shapely.box(5, 5, 32, 15),  # attached houses: 150 m2 on the first lot, 120 m2 on the second
        shapely.box(25, 20, 41, 28),  # crosses the line by 8 m2, a drafting error
        shapely.box(100, 0, 110, 10),  # no lot
    ])
    assert link_lots(outlines, lots) == [[0, 1], [1], []]


def test_lot_records_add_up_condos_and_ignore_codes():
    def parcel(floors, area):
        return {"ParcAddress": "1 A St", "YearBuilt": "1890", "NumFloors": floors, "NumUnits": "1", "LivingArea": area}

    def tax(address, use, value):
        return {"formated_address": address, "class_descrip": use, "total_assmt": value}

    units = [tax("1 A St Unit 1", "Residential Condo", "100"), tax("1 A St Unit 2", "Residential Condo", "250")]
    condo, group = describe_lot([parcel("1", "700"), parcel("1", "900")], units, None)
    assert (condo, group) == ({"address": "1 A St", "use": "Residential condo", "year": 1890, "units": 2, "value": 350}, "Condo")
    house, _ = describe_lot([parcel("1-SAF", "")], [], "card.pdf")
    assert house == {"address": "1 A St", "year": 1890, "units": 1, "card": "card.pdf"}


def test_field_cards_key_like_the_tax_roll():
    row = {"plat": "45", "lot": "21", "card_image": {"url": "http://x/plat45-lot21 22-1.pdf"}}
    assert field_cards([row, {"plat": "1"}]) == {"045-0021": "https://x/plat45-lot21%2022-1.pdf"}


def test_a_campus_is_not_in_the_building_at_its_center():
    outlines = np.array([shapely.box(40, 40, 60, 60)])
    tree = shapely.STRtree(outlines)
    assert building_of(shapely.box(0, 0, 100, 100), outlines, tree) is None
    assert building_of(shapely.box(38, 38, 60, 60), outlines, tree) == 0
    assert building_of(shapely.Point(50, 50), outlines, tree) == 0


def read_glb(path):
    data = path.read_bytes()
    size = struct.unpack_from("<I", data, 12)[0]
    document, body = json.loads(data[20 : 20 + size]), data[28 + size :]

    def array(index):
        a = document["accessors"][index]
        kind = {5126: "<f4", 5122: "<i2", 5123: "<u2", 5125: "<u4"}[a["componentType"]]
        width = {"VEC3": 3, "SCALAR": 1}[a["type"]]
        view = document["bufferViews"][a["bufferView"]]
        stored = view.get("byteStride", width * np.dtype(kind).itemsize) // np.dtype(kind).itemsize
        return np.frombuffer(body, kind, a["count"] * stored, view["byteOffset"]).reshape(-1, stored)[:, :width]

    for node in document["nodes"]:
        part = document["meshes"][node["mesh"]]["primitives"][0]
        positions = array(part["attributes"]["POSITION"]) * np.array(node.get("scale", 1)) + node.get("translation", 0)
        yield node["extras"], positions, array(part["indices"]).ravel(), part["mode"]


def check_geometry(nodes, slivers=1e-9):
    for extras, positions, indices, mode in nodes:
        ident = extras["id"]
        assert np.isfinite(positions).all(), ident
        assert indices.max() < len(positions), ident
        if mode == 4:
            t = positions[indices.reshape(-1, 3)].astype(float)
            flat = np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1) == 0
            assert flat.mean() < slivers, ident


def test_glb_round_trip(scene, tmp_path):
    solid = [b for b in scene.buildings if b.mesh]
    write_glb(tmp_path / "out.glb", [mesh_node(b.record["id"], b.mesh) for b in solid])
    nodes = list(read_glb(tmp_path / "out.glb"))
    assert [n[0]["id"] for n in nodes] == [b.record["id"] for b in solid]
    check_geometry(nodes)


def test_stepped_positions_come_back_within_half_a_step(tmp_path):
    box = triangulate(extrude(shapely.box(-5432.1, 100.3, -5400.7, 130.9), 12.3))
    write_glb(tmp_path / "far.glb", [{**mesh_node("far", box), "step": 1 / 32}])
    [(_, positions, indices, _)] = read_glb(tmp_path / "far.glb")
    np.testing.assert_allclose(positions, box.positions, atol=1 / 64 + 1e-9)
    np.testing.assert_array_equal(indices.reshape(-1, 3), box.indices)


def test_joined_buildings_can_be_told_apart(scene):
    solid = [b for b in scene.buildings if b.mesh]
    joined = join_nodes("native_mesh", [(n, mesh_node("", b.mesh)) for n, b in enumerate(solid)])
    corners = joined["indices"].reshape(-1)
    for (number, start, count), b in zip(joined["extras"]["parts"], solid, strict=True):
        own = joined["positions"][corners[start : start + count]]
        np.testing.assert_allclose(own, b.mesh.positions[b.mesh.indices].reshape(-1, 3))
        assert solid[number] is b


def test_distant_shape_keeps_volume_and_reaches_the_ground(scene):
    gable = get(scene, "test-1")
    slope = Grid(-60, -60, 2.0, np.full((61, 61), 27.0))
    far = far_mesh(gable, 30.0, slope)
    # 9000 cubic feet over 600 square feet stands 15 feet tall.
    assert far["positions"][:, 1].max() == pytest.approx(30 + 15 * FT_US, abs=0.01)
    assert far["positions"][:, 1].min() == pytest.approx(26)
    t = far["positions"][far["indices"]]
    assert np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])[:, 1].sum() / 2 == pytest.approx(600 * FT_US**2, rel=1e-3)


BUILT = Path(__file__).parent.parent / "web/public/data/providence"


@pytest.mark.skipif(not BUILT.exists(), reason='run "make data" to check the real city')
def test_built_city_is_consistent(tmp_path):
    manifest = json.loads((BUILT / "manifest.json").read_text())
    index = json.loads((BUILT / "index.json").read_text())
    overview = {extras["id"]: extras for extras, *_ in read_glb(BUILT / "overview.glb")}
    assert {"water", "banks", "decks"} <= set(overview)
    assert sum(map(len, index["tiles"].values())) == manifest["counts"]["buildings"]
    assert len({i for ids in index["tiles"].values() for i in ids}) == manifest["counts"]["buildings"]
    side = round(manifest["tiles"]["size_m"] / manifest["tiles"]["step_m"]) + 3
    for key, ids in index["tiles"].items():
        folder = BUILT / "tiles" / key
        features = json.loads((folder / "features.json").read_text())
        assert [f["id"] for f in features] == [index["prefix"] + i for i in ids]
        assert (folder / "heights.bin").stat().st_size == side * side * 2 * 2
        if not ids:
            continue
        nodes = list(read_glb(folder / "buildings.glb"))
        check_geometry(nodes, slivers=0.002)  # 32-bit positions far from the origin flatten a few
        parts = {extras["id"]: [p[0] for p in extras.get("parts", [])] for extras, *_ in nodes}
        if key in manifest["inset"]["tiles"]:
            (tmp_path / "inset.glb").write_bytes(gzip.decompress((folder / "inset.bin").read_bytes()))
            [inset] = read_glb(tmp_path / "inset.glb")
            check_geometry([inset], slivers=0.002)
            assert [p[0] for p in inset[0]["parts"]] == parts["native_mesh"]
        flat = parts.get("outline_only", [])
        solid = parts.get("native_mesh", []) + parts.get("extrusion", [])
        assert sorted(flat + solid) == list(range(len(ids)))
        assert flat == [n for n, f in enumerate(features) if f["height_m"] is None]
        assert sorted(solid) == [n for n, f in enumerate(features) if "facade" in f]
        assert [p[0] for p in overview.get(key, {"parts": []})["parts"]] == sorted(solid)
