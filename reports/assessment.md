# City model assessment

**All 40,668 buildings in Providence are in the model, and 40,554 have their surveyed 3D shape.** Street-level detail is invented on top of those shapes. This table says which is which.

| Part | Basis |
|---|---|
| Building shapes and heights | Surveyed, 2022 LiDAR |
| Hills and shorelines | Surveyed, USGS 1 m terrain, smoothed along streets. Tidal river walls are drawn vertical. |
| Bridges and overpasses | Surveyed, 2022 LiDAR points. Parapets and thickness are invented, and there are no piers. |
| Trees: position, height and crown width | Detected in the 2022 LiDAR points. Branches are invented. |
| Roofs, bridge decks and distant ground | Aerial photo, April 2020, with its shadows and parked cars |
| Wall materials | 11 buildings reviewed, 11,647 estimated from color in the aerial photo, 28,896 guessed from size and shape |
| House colors | Invented wherever the photo does not show the walls, which is most houses |
| Windows, storefronts, lamps, markings, street and sidewalk widths | Invented |
| Sun, clouds, rain and snow | Real sun path and current weather report, illustrated |

| Status | Result |
|---|---|
| Native 3D | 40,554 buildings. No mesh failed to convert. |
| Extrusion fallback | Works in test fixtures and in the comparison view. No real building needed it. |
| Height missing | 114 structures, drawn as outlines |
| No matching footprint | 164 meshes, shown anyway |

## The meshes beat simple blocks

A block takes the footprint and raises it to the roof peak. Citywide, the median mesh fills 79% of its block, so blocks overstate most buildings. The gap is largest where one footprint covers a tower and its low neighbors.

| Close-up, same camera | Mesh | Block |
|---|---|---|
| County Courthouse: courtyards and pitched roofs survive | ![Courthouse mesh](screenshots/review/rigis2022-297912-mesh.jpg) | ![Courthouse block](screenshots/review/rigis2022-297912-block.jpg) |
| One Financial Plaza: the tower separates from its low neighbor | ![Plaza mesh](screenshots/review/rigis2022-297893-mesh.jpg) | ![Plaza block](screenshots/review/rigis2022-297893-block.jpg) |
| Union Station: hipped roof and projecting bays survive | ![Station mesh](screenshots/review/rigis2022-24920-mesh.jpg) | ![Station block](screenshots/review/rigis2022-24920-block.jpg) |

## Fourteen downtown buildings reviewed

**No building outside downtown has been checked against photographs.**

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
- **Wrong IDs.** Five meshes carry another building's ID and were matched to their footprint by shape.
- **Duplicate and overlapping footprints.** Eight duplicates were dropped, and 17 more are already covered by placed buildings.
- **Peak disagreement.** In 2,981 buildings the mesh peak and the recorded height differ by more than 1 m. The viewer shows both numbers and a caution.
- **Vertices below ground.** In 2,775 buildings some vertices dip below the base plane. The ground hides most of them.
- **Roofed-over courtyards.** 78 of 319 courtyards are covered in the mesh.
- **Merged buildings.** One feature can cover several addresses, so counts are features, not buildings.

## Known limits of the city view

- **Trees can be wrong where they touch something else.** Tall trucks, cranes and stacked containers can pass for trees, and trees that overhang a roof are missed near the building.
- **Small rivers are flat.** The Moshassuck, the West River and the upper Woonasquatucket have no water outline in the sources, so they appear only in the photo.
- **Neighboring towns are photo and terrain only.** Buildings stop at the city line.
- **A few harbor storage tanks have windows.** Their surveyed outlines are too ragged to tell from a round house. From far away, all tanks do.
- **Some roofs and walls are rough.** Small slivers and warped edges come from the survey's own shapes.
- **Rail lines have no tracks,** and the ground under overpasses is plain pavement.

## Performance

**Smoothness on a real graphics card or phone has not been measured.** The test machine draws in software, at more than ten seconds a frame, so it says nothing about either.

| Measure | Result |
|---|---|
| First view on the test machine | 2.5 seconds, files served locally |
| Download for the first view | 36 MB, or 19 MB compressed |
| Detailed tiles for the starting view | 13 MB more, or 8 MB compressed |
| Drawn in the starting view | 1.7 million triangles in 103 draw calls |
| All tiles | 795 MB, loaded only where someone goes |

## Open items

1. The city's GIS server (webgis.providenceri.gov) timed out, so city names, heights and demolition codes were not compared.
2. Building names come from a short hand-made list of 13 landmarks downtown.
3. The streets come from the 2026 E-911 roads, whose terms limit them to E-911 mapping. Ask RIGIS before reusing them.
4. Before publishing, confirm the RIGIS terms and credits for derived 3D assets with RIGIS.
