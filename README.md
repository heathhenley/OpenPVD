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
- [National Weather Service API](https://api.weather.gov/stations/KPVD/observations/latest): live weather
- [Open-Meteo](https://open-meteo.com/): backup weather
- [Wikipedia](https://en.wikipedia.org/wiki/List_of_tallest_buildings_in_Rhode_Island): landmark names and heights
- [Wikimedia Commons](https://commons.wikimedia.org/): photos used to check wall materials
- [Open Cambridge](https://github.com/burhanazeem/open-cambridge): wall texture, sky and weather code, MIT
