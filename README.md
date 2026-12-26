# OpenPVD

A 3D model of downtown Providence, Rhode Island, built from public LiDAR data. The viewer is a static site: no keys, accounts, database or live GIS requests.

The first release covers a 1 km square centered at 41.8230° N, 71.4105° W. See [the assessment](reports/downtown-assessment.md) for what the model gets right and wrong.

## Run it

You need Python 3.12+, [uv](https://docs.astral.sh/uv/), Node 22+, and GDAL with the OpenFileGDB driver (built and tested with GDAL 3.10.3).

```sh
sudo apt-get install gdal-bin   # macOS: brew install gdal
make setup                      # install pinned Python and JavaScript packages
make inspect                    # inventory the archive and trace 111 Westminster Street
make data                       # build web/public/data/downtown
make dev                        # http://127.0.0.1:5173
```

`make test` runs the fixture tests and type check. `make build` writes the static site to `web/dist`, and `make preview` serves it on port 4173. `make smoke` drives the built site in Chrome on desktop and phone sizes and refreshes `reports/`; set `CHROME` if Google Chrome is not installed.

The first `make data` downloads about 600 MB and unpacks 860 MB. Later builds read the cache in `data/raw` and work offline.

If Google Drive refuses the download, get [RhodeIsland_rev2.gdb.zip](https://drive.google.com/file/d/19ZIlzTvJLwtep9HrTEJnycC3FGXbIkpl/view) in a browser and point to the ZIP or the unpacked geodatabase:

```sh
RIGIS_GDB=~/Downloads/RhodeIsland_rev2.gdb.zip make data
```

## How it works

`config/downtown.toml` holds the study area, sources, matching thresholds, camera and landmark names.

| Step | Code | What it does |
|---|---|---|
| Acquire | `pipeline/acquire.py` | Downloads, checks and caches the archive and ArcGIS layers. |
| Convert | `pipeline/geometry.py` | Reads multipatch faces with Z intact and triangulates each in its own plane. |
| Assemble | `pipeline/scene.py` | Links meshes to footprints, applies fallbacks and counts every record. |
| Write | `pipeline/build.py`, `pipeline/glb.py` | Writes the scene files and quality report. |
| View | `web/src` | Renders, picks and explains buildings. |

**Coordinates.** Scene units are meters: +X east, +Y up, −Z north, from the study center in EPSG:6568. The archive mixes units: mesh Z is in US survey feet, while its height attributes are in meters.

**Ground.** The ground is flat. Each building moves down by its own base elevation, which `features.json` keeps as `base_elevation_m` in NAVD88.

**Context.** `context.glb` holds water, streets and outlines already in scene coordinates, so the viewer needs no map projection. `context.geojson` holds the same features in WGS84 for use elsewhere.

**Fallbacks.** A building without a mesh is extruded if its footprint has a documented height. Otherwise only its outline is drawn. A mesh without a clear footprint match is still shown.

## Data and credits

- **Buildings:** [RIGIS Buildings 3D scene (2022)](https://www.rigis.org/maps/6bd3d1519b8f4f8e9109fc3524c4dec0/about). Credit USGS, Fugro and RIGIS.
- **Water:** RIGIS Coastal Waters (2014), and RIGIS Lakes and Ponds (1:5,000) for the Woonasquatucket River and Waterplace Basin.
- **Streets:** RIDOT Roads (2016), via RIGIS. Widths are illustrative.
- **Landmark names:** Wikipedia.

RIGIS provides its data as is and asks derived products to acknowledge RIGIS and the primary producers. The source archive and generated scene are not in version control.
