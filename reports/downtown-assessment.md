# Downtown model assessment

**Use the state LiDAR meshes.** All 236 of them converted, and they are clearly better than extruded footprints. The main weakness is the tops of slender buildings: spires, lanterns and domes are cut short or simplified.

| Status | Result |
|---|---|
| Native 3D verified | 236 buildings, from the RIGIS multipatch layer |
| Extrusion fallback | Works in test fixtures and in the comparison view. No real building needed it. |
| Fixture only | Nothing in the displayed scene |
| Height missing | 6 small structures (75 to 295 sq ft), drawn as outlines |

## The meshes beat simple blocks

A block takes the footprint and raises it to the roof peak. The median mesh fills 77% of its block, so blocks overstate most buildings. The gap is largest where one footprint covers a tower and its low neighbors.

| Close-up, same camera | Mesh | Block |
|---|---|---|
| County Courthouse: courtyards and pitched roofs survive | ![Courthouse mesh](screenshots/review/rigis2022-297912-mesh.jpg) | ![Courthouse block](screenshots/review/rigis2022-297912-block.jpg) |
| One Financial Plaza: the tower separates from its low neighbor | ![Plaza mesh](screenshots/review/rigis2022-297893-mesh.jpg) | ![Plaza block](screenshots/review/rigis2022-297893-block.jpg) |
| Union Station: hipped roof and projecting bays survive | ![Station mesh](screenshots/review/rigis2022-24920-mesh.jpg) | ![Station block](screenshots/review/rigis2022-24920-block.jpg) |

## Fourteen buildings reviewed

Each was compared with the 2020 state orthophoto. The tower, City Hall, courthouse, Turk's Head, Grace Church, hotel and One Financial Plaza were also compared with photographs on Wikimedia Commons.

| Building | Finding |
|---|---|
| 111 Westminster Street | Setbacks are right. The lantern is missing: the mesh stops 11 m below the source's own height and 20 m below the published one. |
| One Financial Plaza | Tower is right. It shares one feature with 15 Westminster Street. |
| Textron Tower | Simple shaft and roof equipment are right. |
| Turk's Head Building | Curved front survives as facets. |
| Providence Biltmore | Stepped wings are right. The roof is rough. |
| Providence City Hall | Massing is right. The dome becomes a small pyramid. |
| County Courthouse | Courtyards and roofs are right. The clock tower is about 12 m short. |
| Grace Church | Nave roof is right. The spire is missing: 35 m against a published 63 m. |
| Beneficent Congregational Church | Pitched roof is right. The dome is faceted. |
| Union Station, main block | Hipped roof is right. |
| Convention Center and Omni Hotel (24878) | Merged into one feature. A roof spike rises 23 m above the source height. |
| Riverfront tower (297850) | Right, after correcting a wrong ID in the source. |
| Stepped-roof block (297825) | Both roof levels are right. |
| Riverside block (297899) | Pitched and stepped roofs are right. |

## Problems found in the source

- **Mixed units.** Mesh coordinates are in US survey feet. The height attributes are in meters.
- **One wrong ID.** Two meshes carry building ID 297849. One of them stands on footprint 297850 and was matched there by shape.
- **Four duplicate footprints.** They were dropped.
- **Peak disagreement.** In 22 buildings the mesh peak and the recorded height differ by more than 1 m. The viewer shows both numbers and a caution.
- **Vertices below ground.** In 43 buildings some vertices dip below the base plane. The flat ground hides them.
- **Roofed-over courtyards.** Three of 43 courtyards are covered in the mesh.
- **Merged buildings.** One feature can cover several addresses, so counts are features, not buildings.

## Performance

Measured on an Intel Xeon at 2.60 GHz with 4 threads and no GPU, in Chrome 159 on Linux.

| Check | Target | Result |
|---|---|---|
| Transfer, gzip | under 25 MB | 2.6 MB |
| First usable frame, warm local server | under 3 s | 0.6 s |
| Orbit at 1440 × 900 | at least 30 FPS | **2 FPS, missed with software rendering** |

The frame rate says little about a normal laptop. The app spends 2 ms per frame in JavaScript and issues 184 draw calls for 91,000 triangles; the other 430 ms is the CPU drawing pixels in place of a GPU. Orbit speed on a real GPU, and touch on a real phone, are untested.

## Open items

1. The city's GIS server (webgis.providenceri.gov) timed out, so city names, heights and demolition codes were not compared. No city matching has run on real data.
2. Building names come from a short hand-made list of 13 landmarks.
3. RIDOT publishes no key for its road classes. Class 96 was dropped because it traces the demolished I-195 and other closed streets on the 2020 orthophoto.
4. E-911 roads and addresses are newer but their terms limit them to E-911 mapping, so they are not used.
5. Before publishing, confirm the RIGIS terms and credits for derived 3D assets with RIGIS.

## Recommendation

Keep these meshes as the base for the citywide model. Fix the tops of the main skyline landmarks by hand or from the raw LiDAR points before adding facades. Add terrain next, because the flat ground removes College Hill.
