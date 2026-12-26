"""Download, validate and cache the sources. Every later step reads only the cache."""

import hashlib
import json
import os
import sqlite3
import subprocess
import time
import tomllib
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pyproj

ROOT = Path(__file__).resolve().parent.parent
RAW, WORK = ROOT / "data/raw", ROOT / "data/work"
BATCH = 200


def load_config(area: str) -> dict:
    return tomllib.loads((ROOT / f"config/{area}.toml").read_text())


def sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=1, ensure_ascii=False) + "\n")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def scene_origin(config: dict) -> tuple[float, float]:
    """The local origin in the projected CRS, in US survey feet."""
    area = config["area"]
    to_projected = pyproj.Transformer.from_crs("EPSG:4326", config["crs"]["horizontal"], always_xy=True)
    return to_projected.transform(area["center_lon"], area["center_lat"])


# Building archive


def geodatabase(config: dict) -> tuple[Path, dict]:
    """Path to the unpacked geodatabase, plus its provenance.

    RIGIS_GDB may point to a ZIP or an unpacked .gdb that was downloaded by hand.
    """
    source = config["buildings"]
    local = os.environ.get("RIGIS_GDB")
    if local and Path(local).is_dir():
        return Path(local), {"acquired": None, "sha256": None, "path": f"local geodatabase {Path(local).name}"}

    archive = Path(local) if local else RAW / "rigis_drive/RhodeIsland_rev2.gdb.zip"
    note = archive.with_name(archive.name + ".meta.json") if not local else None
    if not archive.exists():
        print(f"Downloading {source['title']} (about 570 MB)")
        archive.parent.mkdir(parents=True, exist_ok=True)
        partial = archive.with_suffix(".part")
        urllib.request.urlretrieve(source["download"], partial)
        partial.rename(archive)
    if not zipfile.is_zipfile(archive):
        raise SystemExit(
            f"{archive} is not a ZIP. Google Drive may have returned a confirmation page.\n"
            f"Delete it, download {source['manual_download']} in a browser, and set RIGIS_GDB to the file."
        )
    if note and note.exists():
        provenance = json.loads(note.read_text())
    else:
        provenance = {
            "acquired": datetime.fromtimestamp(archive.stat().st_mtime, timezone.utc).isoformat(timespec="seconds"),
            "sha256": sha256(archive),
            "bytes": archive.stat().st_size,
        }
        if note:
            write_json(note, provenance)
    if provenance["sha256"] != source["sha256"]:
        raise SystemExit(
            f"Archive checksum {provenance['sha256']} differs from the one in config. "
            "Review the new data, then update sha256 in the config to accept it."
        )

    target = WORK / "rigis_gdb"
    found = list(target.glob("*.gdb"))
    if not found:
        with zipfile.ZipFile(archive) as z:
            if any(n.startswith("/") or ".." in Path(n).parts for n in z.namelist()):
                raise SystemExit("Archive contains unsafe paths")
            z.extractall(target)  # verifies each member's CRC
        found = list(target.glob("*.gdb"))
    return found[0], provenance


def extract_layers(source: Path, layers: list[str], bounds, output: Path) -> Path:
    """Copy features whose envelope meets the bounds into SQLite, keeping Z and native WKB."""
    output.parent.mkdir(parents=True, exist_ok=True)
    output.unlink(missing_ok=True)
    for layer in layers:
        command = ["ogr2ogr", "-f", "SQLite", "-lco", "FORMAT=WKB", "-lco", "LAUNDER=NO", "-preserve_fid"]
        command += ["-lco", "GEOMETRY_NAME=wkb"]
        command += ["-nlt", "GEOMETRY", "-nln", layer, "-spat", *map(repr, bounds), "-spat_srs", "EPSG:6568"]
        command += ["-update"] if output.exists() else []
        subprocess.run([*command, str(output), str(source), layer], check=True)
    return output


def read_layer(database: Path, layer: str, fid: str = "OBJECTID") -> list[dict]:
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in connection.execute(f'select * from "{layer}" order by "{fid}"')]
    finally:
        connection.close()


# ArcGIS feature services


def get_json(url: str, **params) -> dict:
    request = urllib.request.Request(url, data=urllib.parse.urlencode({"f": "json", **params}).encode())
    with urllib.request.urlopen(request, timeout=60) as response:
        body = json.load(response)
    if "error" in body:
        raise RuntimeError(f"{url}: {body['error']}")
    return body


def arcgis_layer(source: dict, bounds, wkid: int) -> tuple[list[dict], dict]:
    """All features meeting the bounds as WGS84 GeoJSON, fetched by sorted ID batches and cached."""
    folder = RAW / source["id"]
    cached, note = folder / "features.geojson", folder / "meta.json"
    request_bounds = [round(b, 3) for b in bounds]
    if cached.exists() and note.exists():
        meta = json.loads(note.read_text())
        if (meta["bounds"], meta["url"], meta.get("fields")) == (request_bounds, source["url"], source.get("fields")):
            return json.loads(cached.read_text())["features"], meta

    layer = get_json(source["url"])
    id_field = layer.get("objectIdField") or "OBJECTID"
    query = source["url"] + "/query"
    envelope = {
        "where": "1=1",
        "geometry": ",".join(map(str, request_bounds)),
        "geometryType": "esriGeometryEnvelope",
        "spatialRel": "esriSpatialRelIntersects",
        "inSR": wkid,
    }
    ids = sorted(get_json(query, **envelope, returnIdsOnly="true")["objectIds"] or [])
    features = []
    size = min(BATCH, layer["maxRecordCount"])
    for i in range(0, len(ids), size):
        batch = ids[i : i + size]
        wanted = {"objectIds": ",".join(map(str, batch)), "outFields": source.get("fields", "*")}
        page = get_json(query, f="geojson", outSR=4326, returnGeometry="true", **wanted)
        if page.get("exceededTransferLimit") or page.get("properties", {}).get("exceededTransferLimit"):
            raise RuntimeError(f"{source['id']}: transfer limit exceeded")
        features += page["features"]
    returned = sorted(f["properties"][id_field] for f in features)
    if returned != ids:
        raise RuntimeError(f"{source['id']}: expected {len(ids)} unique IDs, received {len(returned)}")
    features.sort(key=lambda f: f["properties"][id_field])
    write_json(folder / "layer.json", layer)
    write_json(cached, {"type": "FeatureCollection", "features": features})
    meta = {
        "url": source["url"],
        "bounds": request_bounds,
        "fields": source.get("fields"),
        "acquired": now(),
        "count": len(features),
        "source_crs": layer["extent"]["spatialReference"],
        "sha256": sha256(cached),
    }
    write_json(note, meta)
    return features, meta


# Rasters and open-data tables


def download(url: str, attempts: int = 4) -> tuple[str, bytes]:
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(url, timeout=180) as response:
                return response.headers.get("content-type", ""), response.read()
        except OSError:
            if attempt == attempts - 1:
                raise
            time.sleep(5 * 2**attempt)
    raise AssertionError("unreachable")


def fetch_many(jobs: list[tuple], workers: int = 4) -> list:
    """Run fetch_cached for each argument tuple, a few at a time, in order."""
    with ThreadPoolExecutor(workers) as pool:
        return list(pool.map(lambda job: fetch_cached(*job), jobs))


def fetch_cached(name: str, url: str, params: dict, kind: str) -> tuple[Path, dict]:
    """Download one response into the cache, reusing it only for an identical request."""
    path = RAW / name
    note = path.with_name(path.name + ".meta.json")
    request = {"url": url, "params": params}
    if path.exists() and note.exists():
        meta = json.loads(note.read_text())
        if meta["request"] == request:
            return path, meta
    content, body = download(f"{url}?{urllib.parse.urlencode(params)}")
    # ArcGIS reports failures as JSON or HTML with a successful status.
    if kind not in content:
        raise RuntimeError(f"{name}: expected {kind}, received {content}: {body[:200]!r}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    meta = {"request": request, "acquired": now(), "sha256": sha256(path)}
    write_json(note, meta)
    return path, meta
