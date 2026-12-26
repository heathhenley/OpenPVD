"""Synthetic buildings, read by GDAL from tests/fixtures and run through the real pipeline.

Fixture coordinates are US survey feet around a study origin at (1000, 2000). Expected values are
worked out by hand from the shapes, in feet, and converted here.
"""

import json
import struct
from pathlib import Path

import numpy as np
import pyproj
import pytest
import shapely

from pipeline.acquire import extract_layers, load_config, read_layer, study_square
from pipeline.build import mesh_node
from pipeline.facades import BLANK, ROOF, WALL, facade_for, texture_coordinates
from pipeline.geometry import FT_US, extrude, to_local, triangulate
from pipeline.glb import write_glb
from pipeline.ground import Grid, bridge_decks, raise_banks, skirt, street_grids, walkable
from pipeline.scene import assemble

FIXTURES = Path(__file__).parent / "fixtures"
EVERYWHERE = (0.0, 0.0, 9999.0, 9999.0)
CONFIG = {"buildings": {"source_id": "test"}, "matching": {"min_iou": 0.80, "min_lead": 0.15}}


@pytest.fixture(scope="module")
def scene(tmp_path_factory):
    folder = tmp_path_factory.mktemp("fixtures")
    meshes = extract_layers(FIXTURES / "meshes.csv", ["meshes"], EVERYWHERE, folder / "m.sqlite")
    footprints = extract_layers(FIXTURES / "footprints.csv", ["footprints"], EVERYWHERE, folder / "f.sqlite")
    return assemble(
        read_layer(meshes, "meshes"), read_layer(footprints, "footprints", "bID"), (1000.0, 2000.0), 100.0, CONFIG
    )


def get(scene, ident):
    return next(b for b in scene.buildings if b.record["id"] == ident)


def test_axes_and_units():
    feet = 1 / FT_US
    moved = to_local(np.array([[100 * feet, 0, 0], [0, 100 * feet, 0], [0, 0, 10 * feet]]), (0, 0), 0)
    np.testing.assert_allclose(moved, [[100, 0, 0], [0, 0, -100], [0, 10, 0]], atol=1e-9)


def test_projection_round_trip_at_center_and_corners():
    config = load_config("downtown")
    (x, y), (west, south, east, north) = study_square(config)
    crs = config["crs"]["horizontal"]
    inverse = pyproj.Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    forward = pyproj.Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    assert (east - west) * FT_US == pytest.approx(1000)
    for px, py in [(x, y), (west, south), (west, north), (east, south), (east, north)]:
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


@pytest.fixture
def river():
    """Street level is 5 m. A 20 m river at 0 m runs north to south, and a 10 m street crosses it."""
    x = np.arange(-60, 61, 2.0)
    terrain = Grid(-60, -60, 2.0, np.tile(np.where(np.abs(x) <= 10, 0.0, 5.0), (61, 1)))
    street = {"name": "Main St", "width": 10.0, "footway": False, "two_way": True}
    street["line"] = shapely.LineString([(-60, 0), (60, 0)])
    return terrain, shapely.box(-10, -60, 10, 60), street


def test_bridge_carries_walkers_over_the_river(river):
    terrain, water, street = river
    assert raise_banks(terrain, water) == pytest.approx(0)
    np.testing.assert_allclose(terrain.values, 5)  # banks now reach over the water, with no slope
    decks = bridge_decks([street], water, terrain)
    building = shapely.box(20, 10, 30, 20)  # local (X, -Z), so it stands north of the street
    walk, blocked = walkable(terrain, decks, building, water)
    at = lambda x, z: blocked[round(z + 60), round(x + 60)]  # noqa: E731
    assert len(decks) == 1
    assert walk.sample(0, 0) == pytest.approx(5)
    assert not at(0, 0) and not at(0, 7)  # roadway and bridge sidewalk
    assert at(0, 9) and at(0, -30)  # open water beside the bridge
    assert at(25, -15) and not at(25, 15)


def test_street_grids_measure_curbs_and_crossings(river):
    street = river[2]
    side = {**street, "name": "Side St", "width": 8.0, "line": shapely.LineString([(30, -60), (30, 60)])}
    curb, marks = street_grids([street, {**side, "two_way": False}], RIVER_SCENE)
    at = lambda grid, x, z: grid[int((z + 60) / 0.5), int((x + 60) / 0.5)] / 255  # noqa: E731
    assert at(curb, -30, 0) * 16 - 8 == pytest.approx(-5 + 0.25, abs=0.05)  # cell centers sit 0.25 m off
    assert at(curb, -30, 7) * 16 - 8 == pytest.approx(2.25, abs=0.05)
    assert at(marks[..., 0], -30, 3) * 16 - 8 == pytest.approx(-at(marks[..., 0], -30, -3.5) * 16 + 8, abs=0.1)
    assert at(marks[..., 1], 20, 0) * 8 == pytest.approx(5.75, abs=0.05)  # Side St's curb is at x = 26
    assert at(marks[..., 1], -30, 0) == 1
    assert (at(marks[..., 2], -30, 0), at(marks[..., 2], 30, -40)) == (1, 0)


def test_windows_fill_walls_with_whole_bays_and_stories():
    # 13.5 x 27 m plan and 11.1 m tall, standing at 50 m: 5 and 10 bays of 2.7 m, 3 stories of 3.7 m.
    mesh = triangulate(extrude(shapely.box(0, 0, 13.5, 27), 11.1))
    mesh.positions[:, 1] += 50
    uv, info = texture_coordinates(mesh, 11.1, 50.0, (0.0, 0.0), (0, -27, 27, 27))
    walls = info[:, 1] == WALL
    for face in np.unique(mesh.face[walls]):
        spans = np.ptp(uv[mesh.face == face], axis=0)
        assert spans[0] in (pytest.approx(5), pytest.approx(10))
        assert spans[1] == pytest.approx(3)
    np.testing.assert_allclose(info[walls, 0], 3)
    roof = (mesh.normals[:, 1] > 0.9) & (info[:, 1] == ROOF)
    corner = roof & (mesh.positions[:, 0] > 13) & (mesh.positions[:, 2] < -26)
    np.testing.assert_allclose(uv[corner], [[0.5, 0]], atol=1e-9)  # northeast corner of the plan
    # Leaning 0.1 m east per meter of height moves the same corner 1.11 m across a 27 m wide photo.
    leaning, _ = texture_coordinates(mesh, 11.1, 50.0, (0.1, 0.0), (0, -27, 27, 27))
    np.testing.assert_allclose(leaning[corner], [[0.5 + 1.11 / 27, 0]], atol=1e-9)


def test_skirt_reaches_the_ground_only_where_it_falls_away():
    slope = Grid(-60, -60, 2.0, np.tile(np.linspace(0, 12, 61), (61, 1)))  # rises 0.1 m per meter east
    wall = triangulate(skirt(shapely.box(0, 0, 10, 10), 6.5, slope))
    assert wall.positions[:, 1].min() == pytest.approx(6 - 0.3)
    assert wall.positions[:, 1].max() == pytest.approx(6.5)
    assert wall.normals[wall.positions[:, 0] < 0.01][:, 0].min() == pytest.approx(-1)  # west wall faces west
    assert not np.any(wall.normals[:, 0] > 0.9)  # the uphill side needs none
    _, info = texture_coordinates(wall, 10, 6.5, (0, 0), RIVER_SCENE)
    assert (info[:, 1] == BLANK).all()


def test_wall_material_says_where_it_came_from():
    record = {"id": "test-1", "height_m": 30.0}
    review = {"material": "stone", "tone": "0", "color": "#cccccc", "shops": "no", "source": "Photo"}
    assert facade_for(record, 900, (150, 80, 60), {"test-1": review})["basis"] == "reviewed"
    red = facade_for(record, 900, (150, 80, 60), {})
    assert (red["material"], red["basis"], red["color"]) == ("brick", "aerial", "#96503c")
    assert facade_for(record, 900, (190, 185, 175), {})["material"] in ("stone", "stucco")
    assert facade_for(record, 900, None, {})["basis"] == "size"


def read_glb(path):
    data = path.read_bytes()
    size = struct.unpack_from("<I", data, 12)[0]
    document, body = json.loads(data[20 : 20 + size]), data[28 + size :]

    def array(index):
        a = document["accessors"][index]
        kind = {5126: "<f4", 5123: "<u2", 5125: "<u4"}[a["componentType"]]
        width = {"VEC3": 3, "SCALAR": 1}[a["type"]]
        start = document["bufferViews"][a["bufferView"]]["byteOffset"]
        return np.frombuffer(body, kind, a["count"] * width, start).reshape(-1, width)

    for node in document["nodes"]:
        part = document["meshes"][node["mesh"]]["primitives"][0]
        yield node["extras"]["id"], array(part["attributes"]["POSITION"]), array(part["indices"]).ravel(), part["mode"]


def check_geometry(nodes):
    for ident, positions, indices, mode in nodes:
        assert np.isfinite(positions).all(), ident
        assert indices.max() < len(positions), ident
        if mode == 4:
            t = positions[indices.reshape(-1, 3)].astype(float)
            assert (np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1) > 0).all(), ident


def test_glb_round_trip(scene, tmp_path):
    solid = [b for b in scene.buildings if b.mesh]
    write_glb(tmp_path / "out.glb", [mesh_node(b.record["id"], b.mesh) for b in solid])
    nodes = list(read_glb(tmp_path / "out.glb"))
    assert [n[0] for n in nodes] == [b.record["id"] for b in solid]
    check_geometry(nodes)


BUILT = Path(__file__).parent.parent / "web/public/data/downtown"


@pytest.mark.skipif(not BUILT.exists(), reason='run "make data" to check the real scene')
def test_built_downtown_scene_is_consistent():
    features = {f["id"]: f for f in json.loads((BUILT / "features.json").read_text())["features"]}
    counts = json.loads((BUILT / "manifest.json").read_text())["counts"]
    assert len(features) == counts["buildings"]
    solid = list(read_glb(BUILT / "buildings.glb"))
    blocks = list(read_glb(BUILT / "blocks.glb"))
    context = list(read_glb(BUILT / "context.glb"))
    check_geometry(solid + blocks + context)
    flat = {n[0] for n in context} - {"water", "banks", "decks", "outlines"}
    assert {n[0] for n in solid} | flat == set(features)
    assert not {n[0] for n in solid} & flat
    assert {n[0] for n in blocks} <= set(features)
    assert flat == {i for i, f in features.items() if f["height_m"] is None}
    grid = json.loads((BUILT / "manifest.json").read_text())["terrain"]
    assert (BUILT / "heights.bin").stat().st_size == grid["rows"] * grid["columns"] * 2 * 2
    assert {i for i, f in features.items() if "facade" in f} == {n[0] for n in solid}
