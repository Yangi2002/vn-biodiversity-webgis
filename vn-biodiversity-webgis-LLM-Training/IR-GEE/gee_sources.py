"""Earth Engine sources and monthly reductions for the Vietnam grid."""

import math
import time
from datetime import date

ANALYSIS_CRS = "EPSG:4326"

DW_CLASSES = (
    "water", "trees", "grass", "flooded_vegetation", "crops", "shrub_and_scrub",
    "built", "bare", "snow_and_ice",
)


def source(asset, scale, units, method, *, native=False, reference=None):
    return {
        "asset_id": asset,
        "catalog_url": "https://developers.google.com/earth-engine/datasets/catalog/" + asset.replace("/", "_"),
        "scale_m": scale,
        "units": units,
        "method": method,
        "native_grid": native,
        "reference": reference,
    }


SOURCES = {
    "sentinel2": source("COPERNICUS/S2_SR_HARMONIZED", 100,
        {"ndvi": "dimensionless"}, "Monthly median of cloud-masked Sentinel-2 NDVI sampled on a 100 m analysis grid"),
    "dynamic_world": source("GOOGLE/DYNAMICWORLD/V1", 100, {
        **{"prob_" + name: "probability" for name in DW_CLASSES},
        **{"fraction_" + name: "fraction_of_confident_valid_pixels" for name in DW_CLASSES},
        "confident_fraction": "fraction_of_valid_pixels",
    }, "Mean monthly class probabilities sampled at 100 m; argmax accepted at probability >= 0.60"),
    "chirps": source("UCSB-CHC/CHIRPS/V3/PENTAD", 5566,
        {"observed_precipitation_mm": "mm"}, "Sum of six CHIRPS pentads on the native grid", native=True),
    "era5_land": source("ECMWF/ERA5_LAND/MONTHLY_AGGR", 11132, {
        "air_temperature_c": "degC", "soil_temperature_0_7cm_c": "degC",
        "soil_water_0_7cm": "m3/m3", "precipitation_mm": "mm",
    }, "ERA5-Land monthly aggregation on the native grid; air at 2 m and soil at 0–7 cm", native=True),
    "era5_land_hourly_rh": source("ECMWF/ERA5_LAND/HOURLY", 11132,
        {"relative_humidity_pct": "%"},
        "Monthly mean of hourly 2 m relative humidity calculated from temperature and dewpoint on the native grid",
        native=True),
    "modis_lst": source("MODIS/061/MOD11A2", 1000,
        {"lst_day_c": "degC", "lst_night_c": "degC"},
        "Mean of quality-filtered MODIS 8-day composites starting in the calendar month", native=True),
    "nasadem": source("NASA/NASADEM_HGT/001", 30,
        {"elevation_m": "m", "slope_deg": "degree"},
        "Static NASADEM elevation and slope", reference=["2000-02-11", "2000-02-23"]),
    "jrc_water": source("JRC/GSW1_4/GlobalSurfaceWater", 30,
        {"water_occurrence_pct": "%", "water_seasonality_months": "months"},
        "JRC water history on valid pixels; occurrence 1984–2021 and seasonality in 2021",
        reference=["1984-03-16", "2022-01-01"]),
}


def prepare(ee, name, image):
    if name == "sentinel2":
        scl = image.select("SCL")
        clear = scl.remap([2, 4, 5, 6], [1, 1, 1, 1], 0)
        nir, red = image.select("B8"), image.select("B4")
        denominator = nir.add(red)
        return nir.subtract(red).divide(denominator).rename("ndvi").updateMask(clear.And(denominator.neq(0)))
    if name == "dynamic_world":
        return image.select(list(DW_CLASSES))
    if name == "chirps":
        rain = image.select("precipitation")
        return rain.updateMask(rain.gte(0)).rename("observed_precipitation_mm")
    if name == "era5_land":
        rain = image.select("total_precipitation_sum")
        return ee.Image.cat([
            image.select("temperature_2m").subtract(273.15).rename("air_temperature_c"),
            image.select("soil_temperature_level_1").subtract(273.15).rename("soil_temperature_0_7cm_c"),
            image.select("volumetric_soil_water_layer_1").rename("soil_water_0_7cm"),
            rain.multiply(1000).updateMask(rain.gte(0)).rename("precipitation_mm"),
        ])
    if name == "era5_land_hourly_rh":
        def exponent(band):
            kelvin = image.select(band)
            return kelvin.subtract(273.16).multiply(17.502).divide(kelvin.subtract(32.19))

        return exponent("dewpoint_temperature_2m").subtract(exponent("temperature_2m")).exp().multiply(100).clamp(
            0, 100
        ).rename("relative_humidity_pct")
    if name == "modis_lst":
        bands = []
        for period in ("Day", "Night"):
            raw = image.select(f"LST_{period}_1km")
            qc = image.select(f"QC_{period}")
            valid = qc.bitwiseAnd(15).eq(0).And(qc.rightShift(6).bitwiseAnd(3).eq(0)).And(raw.gt(0))
            bands.append(raw.multiply(0.02).subtract(273.15).rename(f"lst_{period.lower()}_c").updateMask(valid))
        return ee.Image.cat(bands)
    if name == "nasadem":
        elevation = image.select("elevation")
        return elevation.rename("elevation_m").addBands(ee.Terrain.slope(elevation).rename("slope_deg"))
    if name == "jrc_water":
        water = image.select(["occurrence", "seasonality"], ["water_occurrence_pct", "water_seasonality_months"])
        return water.unmask(0).updateMask(water.mask().gt(0))
    raise ValueError(f"Unknown Earth Engine source {name}")


def request(ee, callback):
    for attempt in range(3):
        try:
            return callback()
        except ee.EEException as exc:
            reason = str(exc).lower()
            retryable = any(term in reason for term in ("429", "503", "temporarily unavailable", "rate limit", "internal error"))
            if not retryable or attempt == 2:
                raise
            time.sleep(3 * (2 ** attempt))


def imagery(ee, name, spec, start, end, extent):
    """Return a statistic image, period status, image count, and extraction grid."""
    projection = {"crs": ANALYSIS_CRS, "scale": spec["scale_m"]}
    if spec["reference"]:
        return prepare(ee, name, ee.Image(spec["asset_id"])), "ok", 1, projection

    scenes = ee.ImageCollection(spec["asset_id"]).filterDate(start, end).filterBounds(extent)
    if name == "sentinel2":
        scenes = scenes.filter(ee.Filter.lte("CLOUDY_PIXEL_PERCENTAGE", 80))
    if name == "era5_land_hourly_rh":
        scenes = ee.ImageCollection(scenes.distinct("system:time_start"))

    count = request(ee, lambda: scenes.size().getInfo())
    if not count:
        return None, "no_images", 0, projection
    expected = {
        "chirps": 6, "era5_land": 1,
        "era5_land_hourly_rh": (date.fromisoformat(end) - date.fromisoformat(start)).days * 24,
    }.get(name)
    if expected is not None and count != expected:
        return None, "unexpected_monthly_count" if count > expected else "incomplete_month", count, projection

    if spec["native_grid"]:
        band = "temperature_2m" if name.startswith("era5_land") else 0
        native = ee.Image(scenes.first()).select(band).projection()
        transform = request(ee, native.getInfo)["transform"]
        projection = {"crs": native, "crsTransform": transform}
    images = scenes.map(lambda image: prepare(ee, name, image))
    if name == "sentinel2":
        return images.median(), "ok", count, projection
    if name == "chirps":
        return images.sum().updateMask(images.count().eq(expected)), "ok", count, projection
    means = images.mean()
    if name == "era5_land_hourly_rh":
        means = means.updateMask(images.count().eq(expected))
    if name == "dynamic_world":
        confidence = means.reduce(ee.Reducer.max()).gte(0.60)
        label = means.toArray().arrayArgmax().arrayGet([0])
        fractions = [label.eq(i).updateMask(confidence).rename("fraction_" + name)
                     for i, name in enumerate(DW_CLASSES)]
        means = means.rename(["prob_" + name for name in DW_CLASSES]).addBands(
            ee.Image.cat(fractions)).addBands(confidence.rename("confident_fraction"))
    return means, "ok", count, projection


def reduce_cells(ee, image, units, cells, projection):
    if image is None:
        return {cell["region_id"]: {} for cell in cells}

    features = ee.FeatureCollection([
        ee.Feature(ee.Geometry(cell["aoi_geometry"], proj="EPSG:4326", geodesic=False),
                   {"region_id": cell["region_id"]})
        for cell in cells
    ])
    valid = image.select(list(units)).mask().gt(0).unmask(0, False).rename([key + "_valid" for key in units])
    reducer = ee.Reducer.mean().combine(ee.Reducer.minMax(), sharedInputs=True).combine(
        ee.Reducer.count(), sharedInputs=True)
    reduced = image.select(list(units)).addBands(valid).reduceRegions(
        collection=features, reducer=reducer, tileScale=4, maxPixelsPerRegion=5_000_000, **projection,
    ).map(lambda feature: ee.Feature(None, feature.toDictionary()))

    try:
        response = request(ee, lambda: reduced.getInfo()["features"])
    except ee.EEException as exc:
        reason = str(exc).lower()
        if len(cells) == 1 or not any(term in reason for term in ("time", "deadline", "memory", "aggregation", "too large")):
            raise
        split = len(cells) // 2
        return (reduce_cells(ee, image, units, cells[:split], projection)
                | reduce_cells(ee, image, units, cells[split:], projection))

    values = {feature["properties"]["region_id"]: feature["properties"] for feature in response}
    if len(response) != len(cells) or set(values) != {cell["region_id"] for cell in cells}:
        raise ValueError("Earth Engine returned an incomplete or duplicate set of grid cells")
    return values


def finite(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None
