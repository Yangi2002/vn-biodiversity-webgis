"""Import licensed GBIF occurrence records as structured evidence, not prose."""

import argparse
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import time

import httpx


API_URL = "https://api.gbif.org/v1/occurrence/search"
PAGE_SIZE = 300
ALLOWED_LICENSES = {"CC0 1.0", "CC BY 4.0"}


def _get_page(client, dataset_key, offset, limit):
    params = {"datasetKey": dataset_key, "offset": offset, "limit": limit}
    for attempt in range(4):
        response = client.get(API_URL, params=params)
        if response.status_code == 429 or response.status_code >= 500:
            if attempt == 3:
                response.raise_for_status()
            delay = response.headers.get("Retry-After")
            time.sleep(float(delay) if delay and delay.replace(".", "", 1).isdigit() else 2 ** attempt)
            continue
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise ValueError("GBIF returned an invalid occurrence page")
        return payload
    raise RuntimeError("GBIF request failed")


def _record(item, dataset):
    key = item.get("key")
    if not key or item.get("datasetKey") != dataset["gbif_dataset_key"]:
        return None
    return {
        "gbif_id": key,
        "dataset_key": dataset["gbif_dataset_key"],
        "dataset_name": dataset["name"],
        "dataset_doi": dataset["doi"],
        "source_url": f"https://www.gbif.org/occurrence/{key}",
        "scientific_name": item.get("scientificName"),
        "accepted_scientific_name": item.get("acceptedScientificName"),
        "taxon_rank": item.get("taxonRank"),
        "basis_of_record": item.get("basisOfRecord"),
        "event_date": item.get("eventDate"),
        "country_code": item.get("countryCode"),
        "state_province": item.get("stateProvince"),
        "locality": item.get("locality"),
        "decimal_latitude": item.get("decimalLatitude"),
        "decimal_longitude": item.get("decimalLongitude"),
        "coordinate_uncertainty_meters": item.get("coordinateUncertaintyInMeters"),
        "issues": item.get("issues", []),
        "license": item.get("license") or dataset["declared_license"],
        "rights_holder": item.get("rightsHolder"),
        "publisher": item.get("publisher"),
    }


def import_occurrences(config_path: Path, output: Path, max_per_dataset: int = 2000):
    if max_per_dataset < 1 or max_per_dataset > 100000:
        raise ValueError("max_per_dataset must be between 1 and 100000")
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite: {output}")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    datasets = [dataset for dataset in config["datasets"]
                if dataset["declared_license"] in ALLOWED_LICENSES]
    if not datasets:
        raise ValueError("No datasets with an allowed license")
    rows = []
    summary = []
    with httpx.Client(timeout=30, headers={"User-Agent": "VN-Biodiversity-WebGIS/AI02"}) as client:
        for dataset in datasets:
            offset = 0
            total = None
            seen = set()
            while offset < max_per_dataset:
                page = _get_page(client, dataset["gbif_dataset_key"], offset,
                                 min(PAGE_SIZE, max_per_dataset - offset))
                total = page.get("count")
                results = page["results"]
                if not results:
                    break
                for item in results:
                    record = _record(item, dataset)
                    if record and record["gbif_id"] not in seen:
                        seen.add(record["gbif_id"])
                        rows.append(record)
                offset += len(results)
                if page.get("endOfRecords") or (isinstance(total, int) and offset >= total):
                    break
                time.sleep(0.2)
            summary.append({"dataset_key": dataset["gbif_dataset_key"],
                            "license": dataset["declared_license"],
                            "retrieved": len(seen), "gbif_total": total,
                            "complete": isinstance(total, int) and offset >= total})
    output.mkdir(parents=True, exist_ok=False)
    target = output / "occurrences.jsonl"
    with target.open("x", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    manifest = {"retrieved_at": datetime.now(UTC).isoformat(),
                "purpose": "Structured occurrence evidence for RAG and GeoAI; not narrative pretraining",
                "source_api": API_URL, "config_sha256": hashlib.sha256(config_path.read_bytes()).hexdigest(),
                "occurrences_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                "total_records": len(rows), "datasets": summary,
                "excluded_license": "CC BY-NC 4.0 requires a separate scope decision"}
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("configs/scientific-sources.json"))
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--max-per-dataset", type=int, default=2000)
    args = parser.parse_args()
    print(json.dumps(import_occurrences(args.config, args.output_directory,
                                        args.max_per_dataset), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
