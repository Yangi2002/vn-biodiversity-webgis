import { VIETNAM_BOUNDS } from './vietnam-scope';
import { Injectable } from '@nestjs/common';
import { PrismaService } from '../prisma/prisma.service';
import type { OccurrenceOverviewFilters } from './occurrence.service';
import type {
  OccurrenceCellDetail,
  OccurrenceCellSpecies,
  OccurrenceCellTaxonomyGroup,
  OccurrenceMapCell,
  OccurrenceMapOverview,
  OccurrenceMapSummary,
} from './types/occurrence-overview.type';
import type {
  SpeciesOccurrenceFilterOptions,
  SpeciesOccurrenceGadmLevel,
  SpeciesOccurrenceMap,
  SpeciesOccurrencePoint,
} from './types/species-occurrence.type';

const MAP_LEGEND = [
  { label: 'Th\u1ea5p', color: '#dff3df', min: 1, max: 24 },
  { label: 'Trung b\u00ecnh', color: '#9ad29a', min: 25, max: 99 },
  { label: 'Cao', color: '#3c9f64', min: 100, max: 249 },
  { label: 'R\u1ea5t cao', color: '#0f6f43', min: 250, max: null },
];

interface OverviewRow {
  total_occurrences: bigint | number | null;
  total_species: bigint | number | null;
  animal_species: bigint | number | null;
  plant_species: bigint | number | null;
  insect_species: bigint | number | null;
  fungi_species: bigint | number | null;
  protista_species: bigint | number | null;
  algae_species: bigint | number | null;
  unknown_species: bigint | number | null;
  earliest_observed_year: number | null;
  latest_observed_year: number | null;
}

interface CellRow {
  cell_latitude: number;
  cell_longitude: number;
  occurrence_count: bigint | number;
  species_count: bigint | number;
  animal_species: bigint | number;
  plant_species: bigint | number;
  insect_species: bigint | number;
  fungi_species: bigint | number;
  protista_species: bigint | number;
  algae_species: bigint | number;
  unknown_species: bigint | number;
}

interface CellSpeciesRow {
  source_table: string;
  source_group: string;
  species_id: string;
  vietnamese_name: string | null;
  scientific_name: string | null;
  family: string | null;
  order_name: string | null;
  class_name: string | null;
  occurrence_count: bigint | number;
}

interface CellTaxonomyRow {
  rank: string;
  canonical_name: string;
  vietnamese_name: string | null;
  species_count: bigint | number;
  occurrence_count: bigint | number;
}

interface SpeciesOccurrenceSummaryRow {
  total_occurrences: bigint | number | null;
  earliest_observed_year: number | null;
  latest_observed_year: number | null;
  image_count: bigint | number | null;
}

interface SpeciesOccurrenceFilterOptionRow {
  value: string | null;
}

interface SpeciesOccurrencePointRow {
  occurrence_key: string;
  latitude: number;
  longitude: number;
  observed_date: string | null;
  observed_year: number | null;
  location: string | null;
  locality: string | null;
  region: string | null;
  gadm: string | null;
  gadm_level0_gid: string | null;
  gadm_level0_name: string | null;
  gadm_level1_gid: string | null;
  gadm_level1_name: string | null;
  gadm_level2_gid: string | null;
  gadm_level2_name: string | null;
  gadm_level3_gid: string | null;
  gadm_level3_name: string | null;
  observer: string | null;
  quality_grade: string | null;
  basis_of_record: string | null;
  image_url: string | null;
  occurrence_url: string | null;
}

interface SpeciesOccurrenceFilters {
  yearFrom: number;
  yearTo: number;
  region: string | null;
  basisOfRecord: string | null;
  imageMode: string;
  limit: number;
}

@Injectable()
export class OccurrenceRepository {
  constructor(private readonly prisma: PrismaService) {}

  async isSensitive(sourceTable: string, speciesId: string) {
    const [result] = await this.prisma.$queryRaw<{ sensitive: boolean }[]>`
      SELECT EXISTS (
        SELECT 1 FROM species_vnredlist_matches m
        JOIN vnredlist_profiles profile ON profile.profile_id = m.profile_id
        WHERE m.source_table = ${sourceTable} AND m.species_id = ${speciesId}
          AND upper(trim(profile.redlist_category)) = 'EN'
        UNION ALL
        SELECT 1 FROM species_conservation_terms link
        JOIN conservation_terms term ON term.term_id = link.term_id
        WHERE link.source_table = ${sourceTable} AND link.species_id = ${speciesId}
          AND term.term_type = 'redlist_category' AND upper(trim(term.category_code)) = 'EN'
      ) AS sensitive
    `;
    return result.sensitive;
  }

  async getMapOverview(gridSize: number, filters: OccurrenceOverviewFilters): Promise<OccurrenceMapOverview> {
    const queryFilters = this.buildQueryFilters(filters);

    const [result] = await this.prisma.$queryRawUnsafe<{ summary: OverviewRow; cells: CellRow[] }[]>(`
      WITH records AS MATERIALIZED (
        SELECT o.gbif_occurrence_key, o.observed_year, m.source_table, m.species_id,
          ${this.sourceGroupSql} AS source_group,
          floor(o.latitude / $1) * $1 AS cell_latitude,
          floor(o.longitude / $1) * $1 AS cell_longitude
        FROM webgis_occurrence_scope o
        JOIN species_gbif_occurrence_matches m USING (gbif_occurrence_key)
        WHERE NOT o.has_geospatial_issue
          ${queryFilters.yearWhereClause(2, 3)}
          ${queryFilters.sourceTableWhereClause}
      ),
      -- Count species by their composite identity, once per cell and once nationwide.
      per_species AS (
        SELECT cell_latitude, cell_longitude, source_group, source_table, species_id
        FROM records
        GROUP BY GROUPING SETS (
          (cell_latitude, cell_longitude, source_group, source_table, species_id),
          (source_group, source_table, species_id)
        )
      ),
      species_counts AS (
        SELECT cell_latitude, cell_longitude, count(*) AS species_count,
          count(*) FILTER (WHERE source_group = 'animal') AS animal_species,
          count(*) FILTER (WHERE source_group = 'plant') AS plant_species,
          count(*) FILTER (WHERE source_group = 'insect') AS insect_species,
          count(*) FILTER (WHERE source_group = 'fungi') AS fungi_species,
          count(*) FILTER (WHERE source_group = 'protista') AS protista_species,
          count(*) FILTER (WHERE source_group = 'algae') AS algae_species,
          count(*) FILTER (WHERE source_group = 'unknown') AS unknown_species
        FROM per_species GROUP BY cell_latitude, cell_longitude
      ),
      occurrences AS (
        SELECT cell_latitude, cell_longitude, count(*) AS occurrence_count,
          min(observed_year) AS earliest_observed_year, max(observed_year) AS latest_observed_year
        FROM (SELECT DISTINCT gbif_occurrence_key, cell_latitude, cell_longitude, observed_year FROM records) unique_records
        GROUP BY GROUPING SETS ((cell_latitude, cell_longitude), ())
      )
      SELECT (
        SELECT coalesce(to_jsonb(s), '{}'::jsonb) || jsonb_build_object(
          'total_species', coalesce(s.species_count, 0), 'total_occurrences', o.occurrence_count,
          'earliest_observed_year', o.earliest_observed_year, 'latest_observed_year', o.latest_observed_year
        )
        FROM occurrences o LEFT JOIN species_counts s ON s.cell_latitude IS NULL
        WHERE o.cell_latitude IS NULL
      ) AS summary, (
        SELECT coalesce(json_agg(c ORDER BY occurrence_count DESC, cell_latitude, cell_longitude), '[]'::json)
        FROM (SELECT s.*, o.occurrence_count FROM species_counts s
          JOIN occurrences o USING (cell_latitude, cell_longitude)) c
      ) AS cells`, gridSize, queryFilters.yearFrom, queryFilters.yearTo);
    const { summary: summaryRow, cells } = result;
    const mappedCells = this.mapCells(cells);

    return {
      bounds: VIETNAM_BOUNDS,
      gridSize,
      summary: this.mapSummary(summaryRow),
      cells: mappedCells,
      legend: MAP_LEGEND,
    };
  }

  async getSpeciesOccurrences(
    sourceTable: string,
    speciesId: string,
    filters: SpeciesOccurrenceFilters,
  ): Promise<SpeciesOccurrenceMap> {
    const speciesQueryParams = [
      sourceTable,
      speciesId,
      VIETNAM_BOUNDS.minLatitude,
      VIETNAM_BOUNDS.maxLatitude,
      VIETNAM_BOUNDS.minLongitude,
      VIETNAM_BOUNDS.maxLongitude,
      filters.yearFrom,
      filters.yearTo,
      filters.region,
      filters.basisOfRecord,
      filters.imageMode,
    ];
    const speciesOccurrencesCte = this.buildSpeciesOccurrencesCte();

    const [{ summaryRow, pointRows, regionOptions, basisOptions }] = await this.prisma.$queryRawUnsafe<{
      summaryRow: SpeciesOccurrenceSummaryRow;
      pointRows: SpeciesOccurrencePointRow[];
      regionOptions: SpeciesOccurrenceFilterOptionRow[];
      basisOptions: SpeciesOccurrenceFilterOptionRow[];
    }[]>(`
      WITH ${speciesOccurrencesCte},
      filtered AS MATERIALIZED (
        SELECT * FROM species_occurrences
        WHERE ($9::text IS NULL OR region = $9)
          AND ($10::text IS NULL OR basis_of_record = $10 OR quality_grade = $10)
          AND ($11::text = 'all' OR ($11::text = 'with-image' AND has_image)
            OR ($11::text = 'without-image' AND NOT has_image))
      ),
      summary AS (
        SELECT count(*) AS total_occurrences, min(observed_year) AS earliest_observed_year,
          max(observed_year) AS latest_observed_year, count(*) FILTER (WHERE has_image) AS image_count
        FROM filtered
      ),
      points AS (
        SELECT filtered.*, o.gbif_occurrence_key::text AS occurrence_key, o.observed_date,
          o.location,
          nullif(o.source_payload ->> 'locality', '') AS locality,
          nullif(
            concat_ws(
              ', ',
              o.source_payload -> 'gadm' -> 'level3' ->> 'name',
              o.source_payload -> 'gadm' -> 'level2' ->> 'name',
              o.source_payload -> 'gadm' -> 'level1' ->> 'name',
              o.source_payload -> 'gadm' -> 'level0' ->> 'name'
            ),
            ''
          ) AS gadm,
          nullif(o.source_payload -> 'gadm' -> 'level0' ->> 'gid', '') AS gadm_level0_gid,
          nullif(o.source_payload -> 'gadm' -> 'level0' ->> 'name', '') AS gadm_level0_name,
          nullif(o.source_payload -> 'gadm' -> 'level1' ->> 'gid', '') AS gadm_level1_gid,
          nullif(o.source_payload -> 'gadm' -> 'level1' ->> 'name', '') AS gadm_level1_name,
          nullif(o.source_payload -> 'gadm' -> 'level2' ->> 'gid', '') AS gadm_level2_gid,
          nullif(o.source_payload -> 'gadm' -> 'level2' ->> 'name', '') AS gadm_level2_name,
          nullif(o.source_payload -> 'gadm' -> 'level3' ->> 'gid', '') AS gadm_level3_gid,
          nullif(o.source_payload -> 'gadm' -> 'level3' ->> 'name', '') AS gadm_level3_name,
          o.observer, o.image_url, o.occurrence_url
        FROM filtered JOIN gbif_occurrences o USING (gbif_occurrence_key)
        ORDER BY filtered.has_image DESC, o.observed_date DESC NULLS LAST, o.gbif_occurrence_key
        LIMIT $12
      ),
      regions AS (
        SELECT DISTINCT region AS value FROM species_occurrences WHERE region IS NOT NULL ORDER BY value LIMIT 120
      ),
      basis AS (
        SELECT DISTINCT basis_of_record AS value FROM species_occurrences WHERE basis_of_record <> '' ORDER BY value LIMIT 80
      )
      SELECT (SELECT row_to_json(summary) FROM summary) AS "summaryRow",
        (SELECT coalesce(json_agg(points), '[]'::json) FROM points) AS "pointRows",
        (SELECT coalesce(json_agg(regions), '[]'::json) FROM regions) AS "regionOptions",
        (SELECT coalesce(json_agg(basis), '[]'::json) FROM basis) AS "basisOptions"
    `, ...speciesQueryParams, filters.limit);

    return {
      summary: {
        totalOccurrences: this.toNumber(summaryRow?.total_occurrences),
        earliestObservedYear: summaryRow?.earliest_observed_year ?? null,
        latestObservedYear: summaryRow?.latest_observed_year ?? null,
        imageCount: this.toNumber(summaryRow?.image_count),
      },
      filters: this.mapSpeciesOccurrenceFilterOptions(regionOptions, basisOptions),
      points: this.mapSpeciesOccurrencePoints(pointRows),
    };
  }

  async getCellDetail(
    gridSize: number,
    latitude: number,
    longitude: number,
    filters: OccurrenceOverviewFilters,
  ): Promise<OccurrenceCellDetail> {
    const queryFilters = this.buildQueryFilters(filters);

    const speciesUnionCte = this.buildSpeciesUnionCte();

    const queryParams = [
      latitude,
      latitude + gridSize,
      longitude,
      longitude + gridSize,
      queryFilters.yearFrom,
      queryFilters.yearTo,
    ];

    const [{ speciesRows, taxonomyRows }] = await this.prisma.$queryRawUnsafe<{
      speciesRows: CellSpeciesRow[];
      taxonomyRows: CellTaxonomyRow[];
    }[]>(`
      WITH ${speciesUnionCte},
      filtered_occurrences AS MATERIALIZED (
        SELECT o.gbif_occurrence_key, m.source_table, m.species_id, ${this.sourceGroupSql} AS source_group
        FROM webgis_occurrence_scope o
        JOIN species_gbif_occurrence_matches m USING (gbif_occurrence_key)
        WHERE o.latitude >= $1 AND o.latitude < $2
          AND o.longitude >= $3 AND o.longitude < $4
          AND NOT o.has_geospatial_issue
          ${queryFilters.yearWhereClause(5, 6)}
          ${queryFilters.sourceTableWhereClause}
      ),
      species_counts AS (
        SELECT
          source_table,
          species_id,
          source_group,
          count(DISTINCT gbif_occurrence_key) AS occurrence_count
        FROM filtered_occurrences
        GROUP BY source_table, species_id, source_group
      ),
      representatives AS (
        SELECT
        species_counts.source_table,
        species_counts.source_group,
        species_counts.species_id,
        species_union.vietnamese_name,
        species_union.scientific_name,
        species_union.family,
        species_union.order_name,
        species_union.class_name,
        species_counts.occurrence_count
      FROM species_counts
      JOIN species_union
        ON species_union.source_table = species_counts.source_table
       AND species_union.species_id = species_counts.species_id
      ORDER BY species_counts.occurrence_count DESC, species_union.vietnamese_name NULLS LAST
      LIMIT 8
      ),
      taxonomy AS (
        SELECT
        parent.rank,
        parent.canonical_name,
        max(vi.name) AS vietnamese_name,
        count(DISTINCT filtered_occurrences.source_table || ':' || filtered_occurrences.species_id) AS species_count,
        count(DISTINCT filtered_occurrences.gbif_occurrence_key) AS occurrence_count
      FROM filtered_occurrences
      JOIN species_taxonomy st
        ON st.source_table = filtered_occurrences.source_table
       AND st.species_id = filtered_occurrences.species_id
      JOIN taxon_closure tc
        ON tc.descendant_taxon_id = st.taxon_id
      JOIN taxa parent
        ON parent.taxon_id = tc.ancestor_taxon_id
       AND parent.rank IN ('kingdom', 'phylum', 'class', 'order', 'family')
      LEFT JOIN taxon_names vi
        ON vi.taxon_id = parent.taxon_id
       AND vi.language_code = 'vi'
       AND vi.name_type = 'common_name'
      GROUP BY parent.rank, parent.canonical_name
      ORDER BY occurrence_count DESC, species_count DESC, parent.rank
      LIMIT 8
      )
      SELECT (SELECT coalesce(json_agg(representatives), '[]'::json) FROM representatives) AS "speciesRows",
        (SELECT coalesce(json_agg(taxonomy), '[]'::json) FROM taxonomy) AS "taxonomyRows"
      `, ...queryParams);
    return {
      cellId: `${latitude.toFixed(2)}:${longitude.toFixed(2)}`,
      latitude,
      longitude,
      gridSize,
      representativeSpecies: this.mapCellSpecies(speciesRows),
      taxonomyGroups: this.mapCellTaxonomyGroups(taxonomyRows),
    };
  }

  private readonly sourceGroupSql = `CASE m.source_table
    WHEN 'plant_db_vn' THEN 'plant'
    WHEN 'insect_db_vn' THEN 'insect'
    WHEN 'animal_db_vn' THEN 'animal'
    WHEN 'fungi_db_vn' THEN 'fungi'
    WHEN 'algae_db_vn' THEN 'algae'
    WHEN 'protista_db_vn' THEN 'protista'
    ELSE 'unknown'
  END`;

  private buildSpeciesOccurrencesCte(): string {

    return `
      ${this.buildSpeciesUnionCte()},
      species_aliases AS (
        SELECT $1::text AS source_table, $2::text AS species_id
        WHERE EXISTS (SELECT 1 FROM species_union published
          WHERE published.source_table = $1 AND published.species_id = $2)
        UNION
        SELECT duplicate_species.source_table, duplicate_species.species_id
        FROM fungi_db_vn fungi_species
        JOIN (
          SELECT
            'animal_db_vn'::text AS source_table,
            species_id,
            ten_viet_nam AS vietnamese_name,
            ten_latin AS scientific_name
          FROM animal_db_vn
          UNION ALL
          SELECT
            'plant_db_vn'::text AS source_table,
            species_id,
            ten_viet_nam AS vietnamese_name,
            ten_latin AS scientific_name
          FROM plant_db_vn
          UNION ALL
          SELECT
            'insect_db_vn'::text AS source_table,
            species_id,
            ten_viet_nam AS vietnamese_name,
            ten_latin AS scientific_name
          FROM insect_db_vn
        ) duplicate_species
          ON (
            nullif(regexp_replace(lower(coalesce(fungi_species.ten_viet_nam, '')), '\\s+', '', 'g'), '')
              = nullif(regexp_replace(lower(coalesce(duplicate_species.vietnamese_name, '')), '\\s+', '', 'g'), '')
            OR nullif(regexp_replace(lower(coalesce(fungi_species.ten_latin, '')), '[^a-z0-9]+', '', 'g'), '')
              = nullif(regexp_replace(lower(coalesce(duplicate_species.scientific_name, '')), '[^a-z0-9]+', '', 'g'), '')
          )
        WHERE (
            $1::text = 'fungi_db_vn'
            AND fungi_species.species_id = $2::text
          )
          OR (
            duplicate_species.source_table = $1::text
            AND duplicate_species.species_id = $2::text
          )
      ),
      species_occurrences AS MATERIALIZED (
        SELECT DISTINCT scope.gbif_occurrence_key, scope.has_image,
          scope.latitude, scope.longitude, scope.observed_year, scope.region,
          scope.quality_grade, scope.basis_of_record
        FROM species_aliases alias_species
        JOIN species_gbif_occurrence_matches m USING (source_table, species_id)
        JOIN webgis_occurrence_scope scope USING (gbif_occurrence_key)
        WHERE scope.latitude BETWEEN $3 AND $4 AND scope.longitude BETWEEN $5 AND $6
          AND NOT scope.has_geospatial_issue
          AND (scope.observed_year IS NULL OR scope.observed_year BETWEEN $7 AND $8)
      )
    `;
  }

  private buildSpeciesUnionCte(): string {
    return `
      species_union AS (
        SELECT
          'animal_db_vn'::text AS source_table,
          species_id,
          ten_viet_nam AS vietnamese_name,
          ten_latin AS scientific_name,
          ho AS family,
          bo AS order_name,
          lop_nhom AS class_name
        FROM animal_db_vn
        UNION ALL
        SELECT
          'plant_db_vn'::text AS source_table,
          species_id,
          ten_viet_nam AS vietnamese_name,
          ten_latin AS scientific_name,
          ho AS family,
          bo AS order_name,
          lop_nhom AS class_name
        FROM plant_db_vn
        UNION ALL
        SELECT
          'insect_db_vn'::text AS source_table,
          species_id,
          ten_viet_nam AS vietnamese_name,
          ten_latin AS scientific_name,
          ho AS family,
          bo AS order_name,
          lop_nhom AS class_name
        FROM insect_db_vn
        UNION ALL
        SELECT
          'fungi_db_vn'::text AS source_table,
          species_id,
          ten_viet_nam AS vietnamese_name,
          ten_latin AS scientific_name,
          ho AS family,
          bo AS order_name,
          lop_nhom AS class_name
        FROM fungi_db_vn
        UNION ALL
        SELECT
          'algae_db_vn'::text AS source_table,
          species_id,
          ten_viet_nam AS vietnamese_name,
          ten_latin AS scientific_name,
          ho AS family,
          bo AS order_name,
          lop_nhom AS class_name
        FROM algae_db_vn
        UNION ALL
        SELECT
          'protista_db_vn'::text AS source_table,
          species_id,
          ten_viet_nam AS vietnamese_name,
          ten_latin AS scientific_name,
          ho AS family,
          bo AS order_name,
          lop_nhom AS class_name
        FROM protista_db_vn
      )
    `;
  }

  private buildQueryFilters(filters: OccurrenceOverviewFilters) {
    const sourceTableByGroup: Record<Exclude<OccurrenceOverviewFilters['sourceGroup'], 'all'>, string> = {
      animal: 'animal_db_vn',
      plant: 'plant_db_vn',
      insect: 'insect_db_vn',
      fungi: 'fungi_db_vn',
      protista: 'protista_db_vn',
      algae: 'algae_db_vn',
    };
    return {
      yearFrom: filters.yearFrom ?? null,
      yearTo: filters.yearTo ?? null,
      yearWhereClause: (fromParam: number, toParam: number) =>
        `AND ($${fromParam}::int IS NULL OR o.observed_year >= $${fromParam}::int)
         AND ($${toParam}::int IS NULL OR o.observed_year <= $${toParam}::int)`,
      sourceTableWhereClause:
        filters.sourceGroup === 'all' ? '' : `AND m.source_table = '${sourceTableByGroup[filters.sourceGroup]}'`,
    };
  }

  private mapSummary(row?: OverviewRow): OccurrenceMapSummary {
    return {
      totalOccurrences: this.toNumber(row?.total_occurrences),
      totalSpecies: this.toNumber(row?.total_species),
      animalSpecies: this.toNumber(row?.animal_species),
      plantSpecies: this.toNumber(row?.plant_species),
      insectSpecies: this.toNumber(row?.insect_species),
      fungiSpecies: this.toNumber(row?.fungi_species),
      protistaSpecies: this.toNumber(row?.protista_species),
      algaeSpecies: this.toNumber(row?.algae_species),
      unknownSpecies: this.toNumber(row?.unknown_species),
      earliestObservedYear: row?.earliest_observed_year ?? null,
      latestObservedYear: row?.latest_observed_year ?? null,
    };
  }

  private mapCells(rows: CellRow[]): OccurrenceMapCell[] {
    const maxOccurrences = Math.max(...rows.map((row) => this.toNumber(row.occurrence_count)), 1);

    return rows.map((row) => {
      const latitude = Number(row.cell_latitude);
      const longitude = Number(row.cell_longitude);
      const occurrenceCount = this.toNumber(row.occurrence_count);

      return {
        cellId: `${latitude.toFixed(2)}:${longitude.toFixed(2)}`,
        latitude,
        longitude,
        occurrenceCount,
        speciesCount: this.toNumber(row.species_count),
        animalSpecies: this.toNumber(row.animal_species),
        plantSpecies: this.toNumber(row.plant_species),
        insectSpecies: this.toNumber(row.insect_species),
        fungiSpecies: this.toNumber(row.fungi_species),
        protistaSpecies: this.toNumber(row.protista_species),
        algaeSpecies: this.toNumber(row.algae_species),
        unknownSpecies: this.toNumber(row.unknown_species),
        intensity: occurrenceCount / maxOccurrences,
      };
    });
  }

  private mapCellSpecies(rows: CellSpeciesRow[]): OccurrenceCellSpecies[] {
    return rows.map((row) => ({
      sourceTable: row.source_table,
      sourceLabel: this.sourceGroupLabel(row.source_group),
      speciesId: row.species_id,
      vietnameseName: row.vietnamese_name,
      scientificName: row.scientific_name,
      family: row.family,
      orderName: row.order_name,
      className: row.class_name,
      occurrenceCount: this.toNumber(row.occurrence_count),
      detailUrl: `/species/${encodeURIComponent(row.source_table)}/${encodeURIComponent(row.species_id)}`,
    }));
  }

  private sourceGroupLabel(sourceGroup: string): string {
    const labels: Record<string, string> = {
      animal: 'Động vật',
      plant: 'Thực vật',
      insect: 'Côn trùng',
      fungi: 'Nấm',
      protista: 'Nguyên sinh',
      algae: 'Tảo',
      unknown: 'Chưa phân nhóm',
    };

    return labels[sourceGroup] ?? labels.unknown;
  }

  private mapCellTaxonomyGroups(rows: CellTaxonomyRow[]): OccurrenceCellTaxonomyGroup[] {
    return rows.map((row) => ({
      rank: row.rank,
      canonicalName: row.canonical_name,
      vietnameseName: row.vietnamese_name,
      speciesCount: this.toNumber(row.species_count),
      occurrenceCount: this.toNumber(row.occurrence_count),
    }));
  }

  private mapSpeciesOccurrencePoints(rows: SpeciesOccurrencePointRow[]): SpeciesOccurrencePoint[] {
    return rows.map((row) => ({
      occurrenceKey: String(row.occurrence_key),
      latitude: Number(row.latitude),
      longitude: Number(row.longitude),
      observedDate: row.observed_date,
      observedYear: row.observed_year,
      location: row.location,
      locality: row.locality,
      region: row.region,
      gadm: row.gadm,
      gadmLevels: this.mapGadmLevels(row),
      observer: row.observer,
      qualityGrade: row.quality_grade,
      basisOfRecord: row.basis_of_record,
      imageUrl: row.image_url,
      occurrenceUrl: row.occurrence_url,
    }));
  }

  private mapSpeciesOccurrenceFilterOptions(
    regionRows: SpeciesOccurrenceFilterOptionRow[],
    basisRows: SpeciesOccurrenceFilterOptionRow[],
  ): SpeciesOccurrenceFilterOptions {
    return {
      regions: this.mapDistinctOptionValues(regionRows),
      basisOfRecord: this.mapDistinctOptionValues(basisRows),
    };
  }

  private mapDistinctOptionValues(rows: SpeciesOccurrenceFilterOptionRow[]): string[] {
    return rows.map((row) => row.value?.trim()).filter((value): value is string => Boolean(value));
  }

  private mapGadmLevels(row: SpeciesOccurrencePointRow): SpeciesOccurrenceGadmLevel[] {
    return [
      { level: 'level0', gid: row.gadm_level0_gid, name: row.gadm_level0_name },
      { level: 'level1', gid: row.gadm_level1_gid, name: row.gadm_level1_name },
      { level: 'level2', gid: row.gadm_level2_gid, name: row.gadm_level2_name },
      { level: 'level3', gid: row.gadm_level3_gid, name: row.gadm_level3_name },
    ].filter((level) => level.gid || level.name);
  }

  private toNumber(value: bigint | number | null | undefined): number {
    return Number(value ?? 0);
  }
}
