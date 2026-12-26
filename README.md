# OpenPVD

"Claude copy [OpenCambridge](https://github.com/burhanazeem/open-cambridge) but for PVD"

Still just a few prompts old, was just curious what it would look like - but if it's cool might take it further

https://heathhenley.dev/OpenPVD/

## Rebuild it

Needs Python 3.12+, [uv](https://docs.astral.sh/uv/), Node 22+, GDAL (`sudo apt-get install gdal-bin` or `brew install gdal`), 8 GB of memory and a few GB of disk.

```sh
make setup    # install packages
make data     # download the sources (2.3 GB, first time only) and build the map, about half an hour
make dev      # run it locally
make deploy   # build and publish to GitHub Pages
make records  # refresh property records, zoning, bus stops and places without rebuilding the 3D city
```

Pushing to main doesn't update the site, `make deploy` does.

## References

- [RIGIS Buildings 3D scene (2022)](https://www.rigis.org/maps/6bd3d1519b8f4f8e9109fc3524c4dec0/about): USGS, Fugro, RIGIS
- [E-911 Road Centerlines (2026)](https://www.arcgis.com/home/item.html?id=603273fae1224bd5b7dc2b3f4e3cd953): RI E 9-1-1, AK Associates, RIGIS
- [Rhode Island orthophotographs (spring 2020)](https://www.arcgis.com/home/item.html?id=6c5547500c9b47a6b2d056f9bbb8e165): URI Environmental Data Center, RIGIS, CC BY 4.0
- [3D Elevation Program, 1 m terrain](https://www.usgs.gov/3d-elevation-program): USGS
- [LiDAR points, Rhode Island (2022)](https://registry.opendata.aws/usgs-lidar/): USGS
- [Coastal Waters (2014)](https://www.arcgis.com/home/item.html?id=ab526ef72e6e494e9a3bce5d1cda1739): RI Statewide Planning Program, URI EDC, RIGIS
- [Lakes and Ponds (1:5,000)](https://services2.arcgis.com/S8zZg9pg23JUEexQ/arcgis/rest/services/HYDRO_Lakes_and_Ponds_5k_spf/FeatureServer/1): National Grid USA, MicroDATA GIS, RI Water Resources Board, RIDEM, RIGIS
- [Municipalities (1997)](https://services2.arcgis.com/S8zZg9pg23JUEexQ/arcgis/rest/services/BND_Municipalities_1997_spf/FeatureServer/0): RIDOT, RIGIS
- [Providence parcels, assessor data, zoning and historic districts (2026)](https://www.arcgis.com/home/item.html?id=41ccf74c50ab494cb2931015e26be646): City of Providence GIS and Tax Assessor
- [2026 Property Tax Roll](https://data.providenceri.gov/d/p9dd-mw2m): City of Providence Tax Assessor, public domain
- [1940 City Field Assessment Records](https://data.providenceri.gov/d/2pca-62ru): Residential Assessment Records, RG131.3, Providence City Archives, public domain
- [Providence neighborhoods](https://www.arcgis.com/home/item.html?id=d18516adef174becb71099ce5836c65a) and [City Council wards](https://www.arcgis.com/home/item.html?id=edd261014a7f4960a88c52b2f3621b24): City of Providence GIS
- [RIPTA bus stops](https://www.arcgis.com/home/item.html?id=598b0710c40048009f288098d3a17c3c) and [routes](https://www.arcgis.com/home/item.html?id=1c149cad5ecc4940873220a5a1677f58) (October 2026): RIPTA, URI EDC, RIGIS
- [OpenStreetMap](https://www.openstreetmap.org/copyright): named places, © OpenStreetMap contributors, ODbL, extract by [Geofabrik](https://download.geofabrik.de/)
- [National Weather Service API](https://api.weather.gov/stations/KPVD/observations/latest): live weather
- [Open-Meteo](https://open-meteo.com/): backup weather
- [Wikipedia](https://en.wikipedia.org/wiki/List_of_tallest_buildings_in_Rhode_Island): landmark names and heights
- [Wikimedia Commons](https://commons.wikimedia.org/): photos used to check wall materials
- [Open Cambridge](https://github.com/burhanazeem/open-cambridge): wall texture, sky and weather code, MIT
