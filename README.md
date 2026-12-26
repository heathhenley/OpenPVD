# OpenPVD

A 3D model of downtown Providence, Rhode Island, that you can walk around in. Building shapes, hills, roofs and tree positions come from public surveys. The viewer is a static site with no keys, accounts or database. Its only live request is for the current weather, which it can do without.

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

The first `make data` downloads about 620 MB and unpacks 860 MB. Later builds read the cache in `data/raw` and work offline.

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
| Ground | `pipeline/ground.py` | Prepares terrain, riverbanks, bridges, curbs, markings, lamps, trees and walking obstacles. |
| Walls | `pipeline/facades.py` | Picks wall materials, lays out windows and lines up the aerial photo with each roof. |
| Write | `pipeline/build.py`, `pipeline/glb.py` | Writes the scene files and quality report. |
| View | `web/src` | Renders the city and sky, walks, picks and explains buildings. |

**Coordinates.** Scene units are meters: +X east, +Y up, −Z north, from the study center in EPSG:6568. The archive mixes units: mesh Z is in US survey feet, while its height attributes are in meters.

**Ground.** Y is NAVD88 elevation, from the USGS 1 m terrain. Buildings stay at their surveyed base, and plain walls extend down where the ground falls away. Rivers are cut out along the mapped shoreline, with walls up to street level. A deck carries every street that crosses water, plus two footbridges traced by eye.

**Walls.** The aerial photo leans: the roof of 111 Westminster Street sits about 27 m from where it belongs. `photo_lean` finds that shift for each building, which puts the right picture on its roof and shows where its sunlit walls appear in the photo. The build samples those walls for color and guesses the material from it. `config/reviewed_facades.csv` overrides the guess for buildings checked against photos; add rows there to improve the city. The details card says where each material came from.

**Sky and weather.** The sun follows its real path over Providence. Conditions come from the National Weather Service station at T. F. Green Airport, with Open-Meteo as the fallback. If neither answers within five seconds, the sky shows the right time of day without weather.

**Context.** `context.glb` holds water, banks, bridges and outlines already in scene coordinates, so the viewer needs no map projection. `context.geojson` holds the same features in WGS84 for use elsewhere.

**Fallbacks.** A building without a mesh is extruded if its footprint has a documented height. Otherwise only its outline is drawn. A mesh without a clear footprint match is still shown.

## Data and credits

- **Buildings:** [RIGIS Buildings 3D scene (2022)](https://www.rigis.org/maps/6bd3d1519b8f4f8e9109fc3524c4dec0/about). Credit USGS, Fugro and RIGIS.
- **Water:** RIGIS Coastal Waters (2014), and RIGIS Lakes and Ponds (1:5,000) for the Woonasquatucket River and Waterplace Basin.
- **Streets:** E-911 Road Centerlines (2026), RI E 9-1-1 and AK Associates, via RIGIS. **Its terms limit it to E 9-1-1 mapping, so get permission before sharing this site.**
- **Aerial photo:** URI Environmental Data Center and RIGIS, spring 2020, CC BY 4.0.
- **Terrain:** U.S. Geological Survey, 3D Elevation Program.
- **Trees:** City of Providence, 2006 street tree inventory, ODC-BY.
- **Wall textures, sky and weather code:** adapted from [Open Cambridge](https://github.com/burhanazeem/open-cambridge), MIT. The license is in `web/src/vendor/open-cambridge`.
- **Landmark names:** Wikipedia.

Windows, storefronts, street widths, markings, lamps and tree shapes are invented.

RIGIS provides its data as is and asks derived products to acknowledge RIGIS and the primary producers. The source archive and generated scene are not in version control.
