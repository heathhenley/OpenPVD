"""Join public records to the finished city: `python -m pipeline.records providence`, after pipeline.build.

Writes areas.json, stops.json and places.json beside the manifest and lots.json in each tile's folder, then
adds the sources to the manifest.
"""

import json
import re
import subprocess
import sys
from collections import Counter

import numpy as np
import pyproj
import shapely
from shapely.geometry import shape

from .acquire import RAW, ROOT, WORK, arcgis_layer, fetch_cached, load_config, scene_origin, write_json
from .build import city_boundary, write_small_json
from .geometry import FT_US

# One building can cover several lots, such as attached houses. It belongs to every lot that holds at least
# half of it, or a tenth of it and a room's worth of floor.
MAIN_SHARE, PART_SHARE, PART_M2 = 0.5, 0.1, 20.0
TALLEST_FLOORS = 30  # nothing in the city is taller, so higher counts are typing errors
SAME_PLACE_M = 50.0  # OpenStreetMap often has a point and an outline for one place

# The assessor's classes in plain words, and the group each is colored by.
USES = {
    "Single Family": ("Single family", "One family"),
    "2-5 Family": ("2 to 5 family", "2 to 5 family"),
    "Residential Condo": ("Residential condo", "Condo"),
    "apt 6-10 units": ("Apartments, 6 to 10 units", "Apartments, 6 or more"),
    "apt 11+ units": ("Apartments, 11 or more units", "Apartments, 6 or more"),
    "combo 5 units": ("Mixed use, up to 5 units", "Mixed use"),
    "combo 6-10 units": ("Mixed use, 6 to 10 units", "Mixed use"),
    "Combo 11+ units": ("Mixed use, 11 or more units", "Mixed use"),
    "Commercial I": ("Commercial", "Commercial"),
    "Commercial II": ("Commercial", "Commercial"),
    "Commercial Condo": ("Commercial condo", "Commercial"),
    "Industrial": ("Industrial", "Industrial and utility"),
    "Utility": ("Utility", "Industrial and utility"),
    "Amtrak NRR": ("Railroad", "Industrial and utility"),
    "Residential Vacant Land": ("Residential land, listed as vacant", "Land"),
    "CI Vacant Land": ("Commercial or industrial land, listed as vacant", "Land"),
    "Farm Forest": ("Farm or forest", "Land"),
    "Vote of City": ("Exempt by vote of the city", "Public and nonprofit"),
    "Ex - Charter": ("Exempt by charter", "Public and nonprofit"),
    **{name: (name, "Public and nonprofit") for name in (
        "Cemetery", "Charitable", "Church", "Federal", "Hospital", "Library", "Municipal", "School", "State",
    )},
    # These classes give the tax treatment, not the use. Every Miscellaneous record has levy code 8LAW, the tax of
    # 8% of rent in R.I. Gen. Laws 44-5-13.11.
    "Miscellaneous": ("Rental housing taxed at 8% of rent", "Special tax treatment"),
    "44-3-9 Stb": ("Tax stabilization agreement", "Special tax treatment"),
}  # fmt: skip
USE_GROUPS = list(dict.fromkeys(group for _, group in USES.values()))

PLACE_KEYS = ("amenity", "shop", "tourism", "leisure", "office", "craft", "healthcare")
# Street furniture and parking, which would bury the places people look for.
NOT_PLACES = {
    "bench", "bicycle_parking", "bicycle_rental", "bicycle_repair_station", "charging_station", "clock", "fountain",
    "loading_dock", "parking", "parking_entrance", "parking_space", "post_box", "recycling", "shelter",
    "vending_machine", "waste_basket", "waste_disposal", "pitch", "swimming_pool", "track", "information",
}  # fmt: skip


def number(text) -> float:
    """The assessor's numbers are text, with blanks and a few codes such as 1-SAF."""
    try:
        return max(float(text), 0.0)
    except (TypeError, ValueError):
        return 0.0


def link_lots(outlines: np.ndarray, lots: np.ndarray) -> list[list[int]]:
    """The lots each building stands on, the one holding most of it first. Planar meters."""
    pairs = shapely.STRtree(lots).query(outlines, predicate="intersects")
    shared = shapely.area(shapely.intersection(outlines[pairs[0]], lots[pairs[1]]))
    share = shared / shapely.area(outlines)[pairs[0]]
    links: list[list[int]] = [[] for _ in outlines]
    for i in np.argsort(-share, kind="stable"):
        if share[i] >= MAIN_SHARE or (share[i] >= PART_SHARE and shared[i] >= PART_M2):
            links[pairs[0][i]].append(int(pairs[1][i]))
    return links


def describe_lot(parcels: list[dict], roll: list[dict], card: str | None) -> tuple[dict, str | None]:
    """One lot as the viewer shows it, and its color group. A condo has a parcel and a tax record for every unit."""
    use = Counter(r["class_descrip"] for r in roll).most_common(1)[0][0] if roll else None
    if use and use not in USES:
        raise SystemExit(f"The tax roll has a new class, {use!r}. Add it to USES in pipeline/records.py.")
    addresses = [r["formated_address"] for r in roll] or [p["ParcAddress"] for p in parcels]
    address = Counter(re.sub(r"\s+Unit\b.*", "", a or "").strip() for a in addresses).most_common(1)[0][0]
    condo = max(len(parcels), len(roll)) > 1
    years = [y for p in parcels if (y := int(number(p["YearBuilt"])))]
    first = parcels[0]
    floors = number(first["NumFloors"])
    lot = {
        "address": address,
        "use": USES[use][0] if use else None,
        "year": min(years, default=0),
        # A condo's floors and area describe one unit, not the building.
        "floors": 0 if condo or floors > TALLEST_FLOORS else floors,
        "units": max(len(parcels), len(roll)) if condo else int(number(first["NumUnits"])),
        "area_ft2": 0 if condo else round(number(first["LivingArea"])),
        "value": round(sum(number(r["total_assmt"]) for r in roll)),
        "card": card,
    }
    return {k: v for k, v in lot.items() if v}, USES[use][1] if use else None


def table(source: dict) -> tuple[list[dict], dict]:
    """A whole Socrata table."""
    params = {"$select": source["fields"], "$order": ":id", "$limit": 100000}
    path, meta = fetch_cached(f"records/{source['id']}.json", source["url"], params, "json")
    return json.loads(path.read_text()), meta


def field_cards(rows: list[dict]) -> dict[str, str]:
    """The first 1940 card of each lot, keyed like 045-0021."""
    cards: dict[str, str] = {}
    for row in rows:
        plat, lot = (re.match(r"\d+", str(row.get(k, ""))) for k in ("plat", "lot"))
        if plat and lot and "card_image" in row:
            url = row["card_image"]["url"].replace("http://", "https://").replace(" ", "%20")
            cards.setdefault(f"{plat[0]:0>3}-{lot[0]:0>4}", url)
    return cards


def osm_places(source: dict, bounds, forward) -> tuple[list[dict], dict]:
    """Named places with a point to mark, and an outline for those that have one."""
    path, meta = fetch_cached("records/places.osm.pbf", source["url"], {}, "octet-stream")
    places = []
    for layer in ("points", "multipolygons"):
        command = ["ogr2ogr", "-f", "GeoJSON", "/vsistdout/", str(path), layer, "-where", "name IS NOT NULL"]
        command += ["-spat", *map(repr, bounds)]
        text = subprocess.run(command, check=True, capture_output=True, text=True).stdout
        for row in json.loads(text)["features"]:
            p = row["properties"]
            tags = dict(re.findall(r'"([^"]+)"=>"([^"]*)"', p.get("other_tags") or "")) | {k: v for k, v in p.items() if v}
            key = next((k for k in PLACE_KEYS if k in tags), None)
            if not key or tags[key] in NOT_PLACES:
                continue
            geometry = shapely.transform(shapely.make_valid(shape(row["geometry"])), forward)
            ident = f"node/{p['osm_id']}" if layer == "points" else f"way/{p['osm_way_id']}" if p.get("osm_way_id") else f"relation/{p['osm_id']}"
            kind = (key if tags[key] == "yes" else tags[key]).replace("_", " ")
            places.append({"id": ident, "name": p["name"], "kind": kind.capitalize(), "geometry": geometry})
    # Points come first, so an outline repeating a point's name nearby is the duplicate.
    kept: dict[str, list[dict]] = {}
    for place in places:
        same = kept.setdefault(place["name"].lower(), [])
        if all(shapely.distance(place["geometry"], other["geometry"]) > SAME_PLACE_M for other in same):
            same.append(place)
    return [p for same in kept.values() for p in same], meta


def building_of(place, outlines: np.ndarray, tree: shapely.STRtree) -> int | None:
    """The building a place is in. A campus or park is not in the building that happens to be at its center."""
    for i in tree.query(place, predicate="intersects"):
        if place.area == 0 or shapely.intersection(place, outlines[i]).area >= place.area / 2:
            return int(i)
    return None


def join(area: str) -> None:
    config = load_config(area)
    sources, crs, origin = config["records"], config["crs"]["horizontal"], scene_origin(config)
    output = ROOT / f"web/public/data/{area}"
    manifest = json.loads((output / "manifest.json").read_text())
    index = json.loads((output / "index.json").read_text())
    to_feet = pyproj.Transformer.from_crs("EPSG:4326", crs, always_xy=True)

    def local(c):
        return (np.column_stack(to_feet.transform(c[:, 0], c[:, 1])) - np.array(origin)) * FT_US

    def read(name: str) -> tuple[list[dict], np.ndarray]:
        source = sources[name]
        rows, metas[name] = arcgis_layer({**source, "id": f"records/{source['id']}"}, bounds_ft, wkid)
        shapes = [shapely.make_valid(shape(r["geometry"])) if r["geometry"] else shapely.Polygon() for r in rows]
        return [r["properties"] for r in rows], shapely.transform(np.array(shapes), local)

    metas: dict[str, dict] = {}
    wkid = pyproj.CRS(crs).to_epsg()
    boundary, _ = city_boundary(config["boundary"], origin, crs)
    bounds_ft = np.array(boundary.bounds) / FT_US + np.tile(origin, 2)
    bounds_degrees = to_feet.transform_bounds(*bounds_ft, direction="INVERSE")

    context = json.loads((WORK / f"{area}-context.geojson").read_text())["features"]
    footprints = {f["properties"]["id"]: f["geometry"] for f in context if f["properties"]["kind"] == "footprint"}
    ids = [index["prefix"] + i for tile in index["tiles"].values() for i in tile]
    outlines = shapely.transform(np.array([shapely.make_valid(shape(footprints[i])) for i in ids]), local)
    centers = shapely.point_on_surface(outlines)
    tree = shapely.STRtree(outlines)

    # Lots. Condo units repeat the outline of their lot, so records are grouped by the lot they share.
    parcels, shapes = read("parcels")
    roll, metas["tax_roll"] = table(sources["tax_roll"])
    cards, metas["field_cards"] = table(sources["field_cards"])
    card_of = field_cards(cards)
    grouped: dict[str, list[int]] = {}
    for i, p in enumerate(parcels):
        if re.match(r"\d{3}-\d{4}-", p["PROPID"] or ""):
            grouped.setdefault(p["PROPID"][:8], []).append(i)
    taxed: dict[str, list[dict]] = {}
    for row in roll:
        taxed.setdefault(row["tax_map"][:8], []).append(row)
    keys = list(grouped)
    areas = np.array([shapely.union_all(shapes[grouped[k]], grid_size=0.001) for k in keys])
    lots, groups = zip(*(describe_lot([parcels[i] for i in grouped[k]], taxed.get(k, []), card_of.get(k)) for k in keys))
    links = link_lots(outlines, areas)
    largest: dict[int, int] = {}
    for b in np.argsort(-shapely.area(outlines), kind="stable"):
        for lot in links[b][:1]:
            largest.setdefault(lot, int(b))

    # Districts
    def within(name: str, label) -> tuple[list, np.ndarray]:
        rows, areas = read(name)
        labels = [label(r) for r in rows]
        names = sorted({n for n in labels if n})
        found = np.full(len(ids), -1)
        for b, a in zip(*shapely.STRtree(areas).query(centers, predicate="within")):
            if labels[a]:
                found[b] = names.index(labels[a])
        return names, found

    neighborhoods, neighborhood = within("neighborhoods", lambda r: r["lname"])
    wards, ward = within("wards", lambda r: r["districtn"])
    zones, zone = within("zoning", lambda r: r["Code"] and (r["Code"], r["District"]))
    districts, district = within("historic", lambda r: r["AREA"])

    first = 0
    tiles = {}
    for key, members in index["tiles"].items():
        span = range(first, first + len(members))
        first += len(members)
        used = sorted({lot for b in span for lot in links[b]})
        write_small_json(
            output / "tiles" / key / "lots.json",
            {
                "lots": [lots[i] for i in used],
                "of": [[used.index(i) for i in links[b]] for b in span],
                # Garages and other smaller buildings, which the lot's record does not describe.
                "minor": [n for n, b in enumerate(span) if links[b] and largest[links[b][0]] != b],
            },
        )
        main = [links[b][0] if links[b] else None for b in span]
        tiles[key] = {
            "year": [0 if i is None else lots[i].get("year", 0) for i in main],
            "use": [-1 if i is None or not groups[i] else USE_GROUPS.index(groups[i]) for i in main],
            **{
                name: values[span.start : span.stop].tolist()
                for name, values in (("neighborhood", neighborhood), ("ward", ward), ("zone", zone), ("district", district))
            },
        }
    areas_json = {
        "use": USE_GROUPS,
        "neighborhood": neighborhoods,
        "ward": wards,
        "zone": zones,
        "district": districts,
        "tiles": tiles,
    }

    # Stops and places
    routes, _ = read("routes")
    short = {r["route_id"]: r["route_shor"].removesuffix("x") for r in routes}
    natural = lambda name: (not name[0].isdigit(), int(re.match(r"\d*", name)[0] or 0), name)  # noqa: E731
    stops = []
    for row, point in zip(*read("stops")):
        names = sorted({short.get(i, i) for i in json.loads(row["route_info"])["route_id"]}, key=natural)
        stops.append([row["stop_id"], row["stop_name"], round(point.x, 1), round(-point.y, 1), names])
    tops = {
        f["id"]: f["bounds"][1][1]
        for key in index["tiles"]
        for f in json.loads((output / "tiles" / key / "features.json").read_text())
    }
    found, metas["places"] = osm_places(sources["places"], bounds_degrees, local)
    places = []
    for place in found:
        point = shapely.point_on_surface(place["geometry"])
        if not boundary.contains(point):
            continue
        home = building_of(place["geometry"], outlines, tree)
        inside = [ids[home], tops[ids[home]]] if home is not None else [None, None]
        places.append([place["id"], place["name"], place["kind"], round(point.x, 1), round(-point.y, 1), *inside])
    places.sort(key=lambda p: (p[1].lower(), p[0]))

    for name, value in (("areas.json", areas_json), ("stops.json", stops), ("places.json", places)):
        manifest["assets"][name] = {"path": name, "bytes": write_small_json(output / name, value)}
    keep = ("title", "vintage", "page", "credit", "terms")
    manifest["sources"] = [s for s in manifest["sources"] if s["role"] != "records"] + [
        {"id": s["id"], "role": "records", **{k: s[k] for k in keep}, "provenance": {k: metas[name][k] for k in ("acquired", "sha256")}}
        for name, s in sources.items()
    ]
    write_json(output / "manifest.json", manifest)

    report = {
        "buildings": len(ids),
        "on_a_lot": sum(bool(x) for x in links),
        "on_several_lots": sum(len(x) > 1 for x in links),
        "minor_buildings": sum(bool(x) and largest[x[0]] != b for b, x in enumerate(links)),
        "with_year_built": sum(y > 0 for t in tiles.values() for y in t["year"]),
        "with_assessed_value": sum(any("value" in lots[i] for i in x) for x in links),
        "with_1940_card": sum(any("card" in lots[i] for i in x) for x in links),
        **{f"in_a_{name}": int((v >= 0).sum()) for name, v in (("neighborhood", neighborhood), ("ward", ward), ("zone", zone), ("historic_district", district))},
        "lots": len(lots),
        "lots_on_the_tax_roll": sum(k in taxed for k in keys),
        "tax_records_without_a_lot": sum(r["tax_map"][:8] not in grouped for r in roll),
        "bus_stops": len(stops),
        "places": len(places),
        "places_in_a_building": sum(p[5] is not None for p in places),
    }  # fmt: skip
    write_json(ROOT / f"reports/{area}-records.json", report)
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    join(sys.argv[1])
