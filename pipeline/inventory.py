"""`make inspect`: record what the archive contains and trace one building through conversion."""

import platform
import subprocess
import sys

import numpy as np
import pyproj
import shapely

from .acquire import ROOT, geodatabase, load_config, scene_origin, write_json
from .build import city_boundary, load_buildings
from .geometry import FT_US, parse_surfaces
from .scene import convert_mesh


def inspect(area: str) -> None:
    config = load_config(area)
    source = config["buildings"]
    archive, provenance = geodatabase(config)
    listing = subprocess.run(
        ["ogrinfo", "-ro", "-so", "-al", str(archive)], check=True, capture_output=True, text=True
    ).stdout
    (ROOT / f"reports/{area}-ogrinfo.txt").write_text(listing.replace(str(ROOT) + "/", ""))

    origin = scene_origin(config)
    boundary, _ = city_boundary(config["boundary"], origin, config["crs"]["horizontal"])
    meshes, footprints, _ = load_buildings(config, boundary, origin)
    row = next(r for r in meshes if r["BuildingID"] == source["trace_id"])
    faces = parse_surfaces(row["wkb"])
    points = np.concatenate([ring for rings in faces for ring in rings])
    mesh = convert_mesh(row["wkb"], row["min_z"] / FT_US, origin)
    heights = [r["max_z"] - r["min_z"] for r in meshes]
    report = {
        "software": {
            "gdal": subprocess.run(["ogrinfo", "--version"], capture_output=True, text=True).stdout.strip(),
            "python": platform.python_version(),
            "pyproj": pyproj.__version__,
            "shapely": shapely.__version__,
        },
        "archive": provenance,
        "read_around_the_city": {"meshes": len(meshes), "footprints": len(footprints)},
        "source_heights_m": {
            "null": sum(r["height"] is None for r in meshes),
            "nonpositive": sum(h <= 0 for h in heights),
            "under_2m": sum(h < 2 for h in heights),
            "median": round(float(np.median(heights)), 2),
            "max": round(max(heights), 2),
        },
        "trace": {
            "building_id": row["BuildingID"],
            "objectid": row["OBJECTID"],
            "faces": len(faces),
            "source_bounds_ftus": np.stack([points.min(axis=0), points.max(axis=0)]).round(3).tolist(),
            "attribute_min_z_max_z_m": [round(row["min_z"], 3), round(row["max_z"], 3)],
            "mesh_z_range_in_m": [round(float(z) * FT_US, 3) for z in (points[:, 2].min(), points[:, 2].max())],
            "z_convention": "Mesh Z is absolute NAVD88 in US survey feet; min_z, max_z and height are in meters.",
            "output_bounds_m": np.stack([mesh.positions.min(axis=0), mesh.positions.max(axis=0)]).round(3).tolist(),
            "triangles": len(mesh.indices),
            "outward_volume_m3": round(mesh.volume()),
        },
    }
    write_json(ROOT / f"reports/{area}-inventory.json", report)
    for key, value in report["trace"].items():
        print(f"{key}: {value}")


if __name__ == "__main__":
    inspect(sys.argv[1])
