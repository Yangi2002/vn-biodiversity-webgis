"""Read occurrence coordinates using explicit project species links."""

from biodiversity_ai.assistant.ingestion.postgres import PostgresSettings, SPECIES_SOURCE_TABLES
from biodiversity_ai.assistant.occurrence_maps import valid_point


def wants_coordinates(question):
    return any(term in question.casefold() for term in ("tọa độ", "toạ độ", "bản đồ", "occurrence"))


def species_occurrences(hits, limit=200):
    import psycopg
    from psycopg import sql

    identities = {(h.document.metadata.get("source_table"), h.document.metadata.get("species_id")) for h in hits}
    identities = {(table, species) for table, species in identities if table in SPECIES_SOURCE_TABLES and species}
    if len(identities) != 1:
        return []
    table, species = identities.pop()
    settings = PostgresSettings.from_env()
    statement = sql.SQL("""
        SELECT o.gbif_occurrence_key, o.latitude, o.longitude, o.location,
               o.observed_date, o.occurrence_url, o.source_payload
        FROM {matches} m JOIN {occurrences} o USING (gbif_occurrence_key)
        WHERE m.source_table = %s AND m.species_id = %s
          AND o.latitude BETWEEN -90 AND 90 AND o.longitude BETWEEN -180 AND 180
          AND COALESCE(o.has_geospatial_issue, false) = false
          AND NULLIF(o.source_payload->>'informationWithheld', '') IS NULL
          AND NULLIF(o.source_payload->>'dataGeneralizations', '') IS NULL
        ORDER BY o.gbif_occurrence_key LIMIT %s
    """).format(matches=sql.Identifier(settings.schema, "species_gbif_occurrence_matches"),
                 occurrences=sql.Identifier(settings.schema, "gbif_occurrences"))
    with psycopg.connect(settings.dsn, connect_timeout=5) as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        connection.execute("SET LOCAL statement_timeout = '10000ms'")
        rows = connection.execute(statement, (table, species, min(max(limit, 1), 200))).fetchall()
    points = []
    for key, lat, lon, location, date, url, payload in rows:
        if not valid_point(lat, lon):
            continue
        payload = payload or {}
        points.append({"occurrence_id": str(key), "latitude": lat, "longitude": lon,
                       "location": location, "observed_date": date,
                       "scientific_name": hits[0].document.metadata.get("scientific_name"),
                       "source_url": url or f"https://www.gbif.org/occurrence/{key}",
                       "dataset_key": payload.get("datasetKey"),
                       "uncertainty_meters": payload.get("coordinateUncertaintyInMeters")})
    return points
