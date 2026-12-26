"""Bridge decks and trees from the USGS LiDAR points."""

import hashlib
import io
import json
from concurrent.futures import ProcessPoolExecutor

import laspy
import numpy as np
import pyproj
import shapely
from scipy import ndimage

from .acquire import RAW, WORK, download, now
from .geometry import FT_US

CELL_M = 1.0
NONE = -32768  # no reading, in centimeters
HIERARCHY_MISSING = -1
UNCLASSIFIED, BRIDGE = 1, 17
TREE_MIN_M, TREE_MAX_M = 3.0, 35.0
CROWN_FILL = 0.5  # wires and lamp posts cover less of their surroundings than a crown does


def octree(source: dict, area) -> list[str]:
    """Keys of the octree cells that meet an area in the points' own CRS, down to the configured depth."""
    _, body = download(source["url"] + "ept.json")
    west, south, _, east, *_ = json.loads(body)["bounds"]
    shapely.prepare(area)

    def meets(key: str) -> bool:
        depth, x, y, _ = map(int, key.split("-"))
        size = (east - west) / 2**depth
        left, low = west + x * size, south + y * size
        return depth <= source["depth"] and area.intersects(shapely.box(left, low, left + size, low + size))

    keys, pages = set(), ["0-0-0-0"]
    while pages:
        root = pages.pop()
        for key, count in json.loads(download(f"{source['url']}ept-hierarchy/{root}.json")[1]).items():
            if not meets(key):
                continue
            if count == HIERARCHY_MISSING:
                if key != root:
                    pages.append(key)
            elif count:
                keys.add(key)
    return sorted(keys)


def read_cell(job: tuple) -> tuple[str, list]:
    """One cell's checksum, and for each class the raster cells it reaches with their highest elevation."""
    url, path, origin, crs, (west, north, columns, rows) = job
    if not path.exists():
        partial = path.with_suffix(".part")
        partial.write_bytes(download(url)[1])
        partial.rename(path)
    body = path.read_bytes()
    points = laspy.read(io.BytesIO(body))
    kind = np.asarray(points.classification)
    keep = (kind == UNCLASSIFIED) | (kind == BRIDGE)
    to_local = pyproj.Transformer.from_crs("EPSG:3857", crs, always_xy=True)
    x, y = to_local.transform(np.asarray(points.x)[keep], np.asarray(points.y)[keep])
    column = np.floor(((x - origin[0]) * FT_US - west) / CELL_M).astype(int)
    row = np.floor(((origin[1] - y) * FT_US - north) / CELL_M).astype(int)
    inside = (column >= 0) & (row >= 0) & (column < columns) & (row < rows)
    cell = row[inside] * columns + column[inside]
    z, kind = np.asarray(points.z)[keep][inside], kind[keep][inside]
    found = []
    for wanted in (UNCLASSIFIED, BRIDGE):
        own = kind == wanted
        order = np.lexsort((z[own], cell[own]))
        cells, tops = cell[own][order], z[own][order]
        last = np.r_[cells[1:] != cells[:-1], True] if len(cells) else np.zeros(0, bool)
        found.append((cells[last].astype(np.int32), np.rint(tops[last] * 100).clip(NONE + 1, 32767).astype(np.int16)))
    return hashlib.sha256(body).hexdigest(), found


def load_lidar(source: dict, origin, crs: str, extent, workers: int) -> tuple[np.ndarray, np.ndarray, dict]:
    """Highest unclassified return and highest bridge return per square meter, in centimeters NAVD88."""
    west, north, east, south = extent
    columns, rows = round((east - west) / CELL_M), round((south - north) / CELL_M)
    folder = RAW / source["id"]
    folder.mkdir(parents=True, exist_ok=True)
    listing = folder / "cells.json"
    request = {"url": source["url"], "depth": source["depth"], "extent": list(extent)}
    known = json.loads(listing.read_text()) if listing.exists() else {}
    if known.get("request") != request:
        corners = np.array([[west, north], [east, north], [east, south], [west, south]]) * [1, -1] / FT_US + origin
        area = shapely.Polygon(
            np.column_stack(pyproj.Transformer.from_crs(crs, "EPSG:3857", always_xy=True).transform(*corners.T))
        )
        known = {"request": request, "acquired": now(), "cells": octree(source, area)}
        listing.write_text(json.dumps(known))
    saved = WORK / f"{source['id']}.npz"
    if saved.exists():
        rasters = np.load(saved)
        if str(rasters["request"]) == json.dumps(request):
            return rasters["tops"], rasters["bridges"], {**known, "cells": len(known["cells"]), "sha256": str(rasters["sha256"])}

    grid = (west, north, columns, rows)
    jobs = [(f"{source['url']}ept-data/{k}.laz", folder / f"{k}.laz", origin, crs, grid) for k in known["cells"]]
    tops, bridges = (np.full(rows * columns, NONE, np.int16) for _ in range(2))
    digest = hashlib.sha256()
    with ProcessPoolExecutor(workers) as pool:
        for checksum, found in pool.map(read_cell, jobs, chunksize=4):
            digest.update(checksum.encode())
            for raster, (cells, values) in zip((tops, bridges), found):
                raster[cells] = np.maximum(raster[cells], values)
    tops, bridges = tops.reshape(rows, columns), bridges.reshape(rows, columns)
    np.savez_compressed(saved, tops=tops, bridges=bridges, request=json.dumps(request), sha256=digest.hexdigest())
    return tops, bridges, {**known, "cells": len(known["cells"]), "sha256": digest.hexdigest()}


def find_trees(tops: np.ndarray, ground: np.ndarray, covered: np.ndarray) -> np.ndarray:
    """Trees as rows of (column, row, height, crown radius) on the point raster.

    Points that are neither ground, bridge nor building are mostly trees. A crown fills its surroundings,
    which wires, signs and lamp posts do not, and each crown gets one tree at its highest point.
    """
    height = np.where((tops == NONE) | covered, 0, tops / 100 - ground)
    height[(height < TREE_MIN_M) | (height > TREE_MAX_M)] = 0
    leafy = height > 0
    leafy &= ndimage.uniform_filter(leafy.astype(np.float32), 5) >= CROWN_FILL
    crown = ndimage.gaussian_filter(np.where(leafy, height, 0).astype(np.float32), 1.0)
    peak = leafy & (crown == ndimage.maximum_filter(crown, 5))
    rows, columns = np.nonzero(peak)
    order = np.lexsort((columns, rows, -crown[rows, columns]))
    rows, columns = rows[order], columns[order]
    tall = ndimage.maximum_filter(height, 3)[rows, columns]
    radius = np.clip(1.0 + 0.16 * tall, 1.5, 6.0)
    taken = np.zeros(height.shape, bool)
    trees = []
    for r, c, h, reach in zip(rows, columns, tall, radius):
        if taken[r, c]:
            continue
        k = int(np.ceil(reach))
        view = taken[max(r - k, 0) : r + k + 1, max(c - k, 0) : c + k + 1]
        y, x = np.ogrid[max(r - k, 0) - r : max(r - k, 0) - r + view.shape[0], max(c - k, 0) - c : max(c - k, 0) - c + view.shape[1]]
        view |= x * x + y * y <= reach * reach
        trees.append((c, r, h, reach))
    return np.array(trees).reshape(-1, 4)
