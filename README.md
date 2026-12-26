# OpenPVD

A 3D model of Providence, Rhode Island, that you can walk around in. Building shapes, hills, bridges, roofs and trees come from public surveys. The viewer is a static site with no keys, accounts or database. Its only live request is for the current weather, which it can do without.

It covers the whole city. See [the assessment](reports/assessment.md) for what the model gets right and wrong.

**[Walk around it](https://heathhenley.dev/OpenPVD/)**

## Run it

You need Python 3.12+, [uv](https://docs.astral.sh/uv/), Node 22+, and GDAL with the OpenFileGDB driver (built and tested with GDAL 3.10.3).

```sh
sudo apt-get install gdal-bin   # macOS: brew install gdal
make setup                      # install pinned Python and JavaScript packages
make inspect                    # inventory the archive and trace 111 Westminster Street
make data                       # build web/public/data/providence
make dev                        # http://127.0.0.1:5173
```

`make test` runs the fixture tests and type check. `make build` writes the static site to `web/dist`, and `make preview` serves it on port 4173. `make smoke` drives the built site in Chrome on desktop and phone sizes and refreshes `reports/`; set `CHROME` if Google Chrome is not installed.

The first `make data` downloads 2.3 GB, writes an 800 MB site and takes about half an hour on four cores with 8 GB of memory. Later builds read the cache in `data/raw` and work offline.

`make deploy` builds the site from the data on your machine and publishes it to GitHub Pages. It replaces the `gh-pages` branch with one new commit, because the map data is too big to keep a copy of every version.

To see a change sooner, rebuild only some tiles: `uv run python -m pipeline.build providence 0_0 -1_0`. A tile's name is its column and row, counted in 500 m steps east and south of the origin. The rest of the city stays empty until the next full build.

If Google Drive refuses the download, get [RhodeIsland_rev2.gdb.zip](https://drive.google.com/file/d/19ZIlzTvJLwtep9HrTEJnycC3FGXbIkpl/view) in a browser and point to the ZIP or the unpacked geodatabase:

```sh
RIGIS_GDB=~/Downloads/RhodeIsland_rev2.gdb.zip make data
```

## How it works

`config/providence.toml` holds the city boundary, sources, matching thresholds, street widths, camera and landmark names.

| Step | Code | What it does |
|---|---|---|
| Acquire | `pipeline/acquire.py` | Downloads, checks and caches the archive and ArcGIS layers. |
| Convert | `pipeline/geometry.py` | Reads multipatch faces with Z intact and triangulates each in its own plane. |
| Assemble | `pipeline/scene.py` | Links meshes to footprints, applies fallbacks and counts every record. |
| Ground | `pipeline/ground.py` | Prepares terrain, water, bridges, curbs, markings, lamps and walking obstacles. |
| LiDAR | `pipeline/lidar.py` | Reads bridge decks and trees from the survey's raw points. |
| Walls | `pipeline/facades.py` | Picks wall materials, lays out windows and lines up the aerial photo with each roof. |
| Write | `pipeline/build.py`, `pipeline/glb.py` | Cuts the city into tiles and writes them, the light overview and the quality report. |
| View | `web/src` | Renders the city and sky, walks, picks and explains buildings. |

**Tiles.** The city is cut into 500 m squares. `overview.glb` holds a light version of every building, plus all water and bridges, and is always loaded. `web/src/tiles.ts` loads the detailed tiles around the viewer, 14 at a time on a desktop and 9 on a phone, and drops the farthest ones. A building belongs to the tile that holds its center. Each tile keeps its pictures in a layer of a shared texture array, so a roof that reaches into the next tile still finds its photo there.

**Coordinates.** Scene units are meters: +X east, +Y up, −Z north, from an origin downtown in EPSG:6568. The archive mixes units: mesh Z is in US survey feet, while its height attributes are in meters.

**Ground.** Y is NAVD88 elevation, from the USGS 1 m terrain. Buildings stay at their surveyed base, and plain walls extend down where the ground falls away. Water is cut out along the mapped shoreline, each pond at its own level. The tidal rivers get walls up to street level.

**Bridges.** Bare-earth terrain has no bridges, so decks come from the LiDAR points that the survey marked as bridges. A road that passes under a deck is told apart from the one on top by whether it meets the ground at deck height. Walkers can use both levels.

**Trees.** Points that are neither ground, bridge nor building are mostly trees. `find_trees` keeps those that fill their surroundings like a crown does, which rules out wires and lamp posts, and gives each crown one tree at its real height.

**Walls.** The aerial photo leans: the roof of 111 Westminster Street sits about 27 m from where it belongs. `photo_lean` finds that shift for each building, which puts the right picture on its roof and shows where its sunlit walls appear in the photo. The build samples those walls for color and guesses the material from it. `config/reviewed_facades.csv` overrides the guess for buildings checked against photos; add rows there to improve the city. Houses whose walls the photo does not show get an invented paint color. The details card says where each material came from.

**Sky and weather.** The sun follows its real path over Providence. Conditions come from the National Weather Service station at T. F. Green Airport, with Open-Meteo as the fallback. If neither answers within five seconds, the sky shows the right time of day without weather.

**Other uses.** `make data` also writes `data/work/providence-context.geojson` with every footprint, street and shoreline in WGS84.

**Fallbacks.** A building without a mesh is extruded if its footprint has a documented height. Otherwise only its outline is drawn. A mesh without a clear footprint match is still shown.

## Data and credits

- **Buildings:** [RIGIS Buildings 3D scene (2022)](https://www.rigis.org/maps/6bd3d1519b8f4f8e9109fc3524c4dec0/about). Credit USGS, Fugro and RIGIS.
- **Water:** RIGIS Coastal Waters (2014), and RIGIS Lakes and Ponds (1:5,000).
- **Streets:** E-911 Road Centerlines (2026), RI E 9-1-1 and AK Associates, via RIGIS. **Its terms limit it to E 9-1-1 mapping, so ask RIGIS before reusing it.**
- **Aerial photo:** URI Environmental Data Center and RIGIS, spring 2020, CC BY 4.0.
- **Terrain:** U.S. Geological Survey, 3D Elevation Program.
- **Bridges and trees:** U.S. Geological Survey LiDAR points, 2022.
- **City boundary:** RIDOT and RIGIS, 1997.
- **Wall textures, sky and weather code:** adapted from [Open Cambridge](https://github.com/burhanazeem/open-cambridge), MIT. The license is in `web/src/vendor/open-cambridge`.
- **Landmark names:** Wikipedia.

Windows, storefronts, street widths, markings, lamps, branches and most house colors are invented.

RIGIS provides its data as is and asks derived products to acknowledge RIGIS and the primary producers. The source archive and generated scene are not in version control.
