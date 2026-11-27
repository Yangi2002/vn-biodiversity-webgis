"""Render sourced occurrence points; never geocode distribution prose."""

import argparse
import html
import json
import math
from pathlib import Path


def valid_point(latitude, longitude) -> bool:
    return all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
               for v in (latitude, longitude)) and -90 <= latitude <= 90 and -180 <= longitude <= 180


def feature_collection(points):
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [p["longitude"], p["latitude"]]},
         "properties": {key: value for key, value in p.items() if key not in {"latitude", "longitude"}}}
        for p in points if valid_point(p.get("latitude"), p.get("longitude"))
    ]}


def render_map(points) -> str:
    import folium
    import xyzservices.providers as providers
    from folium.plugins import MarkerCluster

    points = [p for p in points if valid_point(p.get("latitude"), p.get("longitude"))]
    if not points:
        raise ValueError("No verified occurrence coordinates to map.")
    result = folium.Map(location=[points[0]["latitude"], points[0]["longitude"]], tiles=None, zoom_start=8)
    for name, provider in (
        ("Street", providers.OpenStreetMap.Mapnik),
        ("Light", providers.CartoDB.Positron),
        ("Satellite", providers.Esri.WorldImagery),
    ):
        folium.TileLayer(provider, name=name, show=name == "Street").add_to(result)
    cluster = MarkerCluster(name="Occurrences").add_to(result)
    for point in points:
        label = "<br>".join(html.escape(str(point.get(key) or "")) for key in (
            "scientific_name", "occurrence_id", "location", "observed_date", "source_url"
        ))
        folium.Marker([point["latitude"], point["longitude"]],
                      popup=folium.Popup(label, max_width=360)).add_to(cluster)
    if len(points) > 1:
        result.fit_bounds([[p["latitude"], p["longitude"]] for p in points], max_zoom=12)
    folium.LayerControl(collapsed=False).add_to(result)
    return result.get_root().render()


def main():
    parser = argparse.ArgumentParser(description="Render occurrence points saved from the Python pipeline.")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    payload = json.loads(args.input.read_text(encoding="utf-8"))
    points = payload["occurrences"] if isinstance(payload, dict) else payload
    rendered = render_map(points)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(rendered)


if __name__ == "__main__":
    main()
