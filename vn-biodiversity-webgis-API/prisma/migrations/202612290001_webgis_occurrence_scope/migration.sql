BEGIN;

-- Keep the WebGIS read model narrow. The original GBIF payload stays in gbif_occurrences.
CREATE TABLE IF NOT EXISTS public.webgis_occurrence_scope (
  gbif_occurrence_key bigint PRIMARY KEY REFERENCES public.gbif_occurrences(gbif_occurrence_key)
    ON UPDATE CASCADE ON DELETE CASCADE,
  latitude double precision NOT NULL,
  longitude double precision NOT NULL,
  observed_year integer,
  region text,
  basis_of_record text,
  quality_grade text,
  has_image boolean NOT NULL,
  missing_date boolean NOT NULL,
  has_geospatial_issue boolean NOT NULL
);

CREATE OR REPLACE FUNCTION public.webgis_vn_scope(o public.gbif_occurrences)
RETURNS SETOF public.webgis_occurrence_scope LANGUAGE sql STABLE AS $$
  SELECT o.gbif_occurrence_key, o.latitude, o.longitude, o.stats_observed_year,
    nullif(trim(o.source_payload #>> '{gadm,level1,name}'), ''),
    o.basis_of_record, o.quality_grade, coalesce(o.image_url <> '', false),
    coalesce(o.observed_date = '', true), coalesce(o.has_geospatial_issue, false)
  WHERE o.latitude BETWEEN 8.2 AND 23.5 AND o.longitude BETWEEN 102.1 AND 109.7
    AND upper(trim(o.source_payload ->> 'countryCode')) = 'VN'
    AND coalesce(nullif(upper(trim(o.source_payload #>> '{gadm,level0,gid}')), ''), 'VNM') = 'VNM'
    AND coalesce(nullif(upper(trim(o.source_payload #>> '{gadm,level1,gid}')), ''), 'VNM.') LIKE 'VNM.%'
$$;

CREATE OR REPLACE FUNCTION public.sync_webgis_occurrence_scope()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO public.webgis_occurrence_scope SELECT * FROM public.webgis_vn_scope(NEW)
  ON CONFLICT (gbif_occurrence_key) DO UPDATE SET
    latitude = EXCLUDED.latitude, longitude = EXCLUDED.longitude,
    observed_year = EXCLUDED.observed_year, region = EXCLUDED.region,
    basis_of_record = EXCLUDED.basis_of_record, quality_grade = EXCLUDED.quality_grade,
    has_image = EXCLUDED.has_image, missing_date = EXCLUDED.missing_date,
    has_geospatial_issue = EXCLUDED.has_geospatial_issue;
  IF NOT FOUND THEN
    DELETE FROM public.webgis_occurrence_scope WHERE gbif_occurrence_key = NEW.gbif_occurrence_key;
  END IF;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS sync_webgis_occurrence_scope ON public.gbif_occurrences;
CREATE TRIGGER sync_webgis_occurrence_scope
AFTER INSERT OR UPDATE OF gbif_occurrence_key, latitude, longitude, source_payload,
  observed_date, basis_of_record, quality_grade, image_url, has_geospatial_issue
ON public.gbif_occurrences FOR EACH ROW EXECUTE FUNCTION public.sync_webgis_occurrence_scope();

INSERT INTO public.webgis_occurrence_scope
SELECT scope.* FROM public.gbif_occurrences o CROSS JOIN LATERAL public.webgis_vn_scope(o) scope
ON CONFLICT (gbif_occurrence_key) DO NOTHING;

CREATE INDEX IF NOT EXISTS idx_webgis_scope_region_year
  ON public.webgis_occurrence_scope(region, observed_year, gbif_occurrence_key);
CREATE INDEX IF NOT EXISTS idx_webgis_scope_year
  ON public.webgis_occurrence_scope(observed_year, gbif_occurrence_key);
CREATE INDEX IF NOT EXISTS idx_webgis_scope_coordinates
  ON public.webgis_occurrence_scope(latitude, longitude, gbif_occurrence_key)
  WHERE NOT has_geospatial_issue;

ANALYZE public.webgis_occurrence_scope;
COMMIT;
