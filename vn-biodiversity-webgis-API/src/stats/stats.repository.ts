import { VIETNAM_OCCURRENCE, VIETNAM_REGION } from '../occurrence/vietnam-scope';
import { compareRegions, type ComparisonRow } from './comparison';
import { Injectable } from '@nestjs/common';
import { PrismaService } from '../prisma/prisma.service';
import type { StatsDashboardQueryDto } from './dto/stats-query.dto';
import type {
  StatsDashboard,
  StatsDataQuality,
  StatsGroupMetric,
  StatsIucnCategoryMetric,
  StatsIucnGenusMetric,
  StatsIucnSpeciesMetric,
  StatsNameMetric,
  StatsRegionMetric,
  StatsRegionYearMetric,
  StatsSpeciesRanking,
  StatsReserveMetric,
  StatsSummary,
  StatsTaxonomyMetric,
  StatsYearMetric,
} from './types/stats-dashboard.type';

interface StatsRow {
  [key: string]: string | number | bigint | null;
}

const SOURCE_GROUP_LABELS: Record<string, string> = {
  animal: 'Động vật',
  plant: 'Thực vật',
  insect: 'Côn trùng',
  fungi: 'Nấm',
  protista: 'Sinh vật nguyên sinh',
  unknown: 'Chưa phân nhóm',
};

const TAXONOMY_RANK_LABELS: Record<string, string> = {
  kingdom: 'Giới',
  phylum: 'Ngành',
  class: 'Lớp',
  order: 'Bộ',
  family: 'Họ',
  genus: 'Chi',
  species: 'Loài',
};

const IUCN_CATEGORY_LABELS: Record<string, string> = {
  EX: 'Tuyệt chủng',
  EW: 'Tuyệt chủng ngoài tự nhiên',
  CR: 'Cực kỳ nguy cấp',
  EN: 'Nguy cấp',
  VU: 'Sắp nguy cấp',
  NT: 'Sắp bị đe dọa',
  LC: 'Ít quan tâm',
  DD: 'Thiếu dữ liệu',
};

@Injectable()
export class StatsRepository {
  constructor(private readonly prisma: PrismaService) {}

  async getSummary(query: StatsDashboardQueryDto): Promise<StatsSummary> {
    const { params, baseCte } = this.buildScope(query);
    const [summaryRow] = await this.prisma.$queryRawUnsafe<StatsRow[]>(`${baseCte}
      SELECT
        count(DISTINCT source_table || ':' || species_id) AS total_species,
        count(DISTINCT gbif_occurrence_key) AS total_occurrences,
        count(DISTINCT region) FILTER (WHERE region IS NOT NULL AND region <> '') AS total_regions,
        min(observed_year) FILTER (WHERE observed_year IS NOT NULL) AS earliest_observed_year,
        max(observed_year) FILTER (WHERE observed_year IS NOT NULL) AS latest_observed_year,
        count(DISTINCT gbif_occurrence_key) FILTER (WHERE image_url IS NOT NULL AND image_url <> '') AS image_count
      FROM filtered_occurrences`, ...params);

    return this.mapSummary(summaryRow);
  }

  async getRegionOptions() {
    const rows = await this.prisma.$queryRawUnsafe<{ region: string }[]>(`
      SELECT DISTINCT ${VIETNAM_REGION} AS region
      FROM gbif_occurrences o
      WHERE latitude BETWEEN 8.2 AND 23.5 AND longitude BETWEEN 102.1 AND 109.7
        AND ${VIETNAM_OCCURRENCE}
        AND ${VIETNAM_REGION} IS NOT NULL
        AND EXISTS (SELECT 1 FROM species_gbif_occurrence_matches m WHERE m.gbif_occurrence_key = o.gbif_occurrence_key)
      ORDER BY region
    `);
    return rows.map(row => row.region);
  }

  getReserveOptions() {
    return this.prisma.$queryRaw<{ sourceId: string; name: string }[]>`
      SELECT source_id AS "sourceId", name FROM nature_reserves ORDER BY name, source_id
    `;
  }

  private comparisonSql() {
    return `WITH
      records AS MATERIALIZED (
        SELECT coalesce(nullif(region, ''), 'Chưa rõ tỉnh') AS region, gbif_occurrence_key,
          source_table || ':' || species_id AS species_key,
          coalesce(nullif(scientific_name, ''), nullif(vietnamese_name, ''), species_id) AS name
        FROM filtered_occurrences
      ),
      region_totals AS (
        SELECT region, count(DISTINCT gbif_occurrence_key) AS region_total
        FROM records WHERE region <> 'Chưa rõ tỉnh' GROUP BY region
      ),
      areas AS (
        SELECT region, region_total, row_number() OVER (ORDER BY region_total DESC, region) AS position
        FROM region_totals WHERE cardinality($13::text[]) = 0
        UNION ALL
        SELECT requested.region, coalesce(region_total, 0), requested.position
        FROM unnest($13::text[]) WITH ORDINALITY AS requested(region, position)
        LEFT JOIN region_totals USING (region)
      ),
      selected_areas AS (SELECT * FROM areas WHERE position <= 20 AND (cardinality($13::text[]) > 0 OR position <= 8)),
      selected_records AS (
        SELECT records.* FROM records JOIN selected_areas USING (region)
      ),
      candidates AS (
        SELECT species_key, max(name) AS name, count(DISTINCT gbif_occurrence_key) AS total
        FROM selected_records GROUP BY species_key
      ),
      selected_species AS (
        SELECT species_key, name, row_number() OVER (ORDER BY total DESC, species_key) AS position
        FROM candidates WHERE cardinality($15::text[]) = 0
        UNION ALL
        SELECT requested.species_key, coalesce(name, requested.species_key), requested.position
        FROM unnest($15::text[]) WITH ORDINALITY AS requested(species_key, position)
        LEFT JOIN candidates USING (species_key)
      ),
      matches AS (
        SELECT region, species_key, gbif_occurrence_key
        FROM selected_records JOIN selected_species USING (species_key)
        WHERE cardinality($15::text[]) > 0 OR position <= 8
      ),
      counts AS (
        SELECT region, species_key, count(DISTINCT gbif_occurrence_key) AS occurrence_count
        FROM matches GROUP BY region, species_key
      ),
      totals AS (
        SELECT region, count(DISTINCT gbif_occurrence_key) AS selected_total, count(DISTINCT species_key) AS species_count
        FROM matches GROUP BY region
      )
      SELECT a.region, a.region_total, s.species_key, s.name,
        coalesce(t.selected_total, 0) AS selected_total, coalesce(t.species_count, 0) AS species_count,
        coalesce(c.occurrence_count, 0) AS occurrence_count
      FROM selected_areas a CROSS JOIN selected_species s
      LEFT JOIN counts c ON c.region = a.region AND c.species_key = s.species_key
      LEFT JOIN totals t ON t.region = a.region
      WHERE cardinality($15::text[]) > 0 OR s.position <= 8
      ORDER BY s.position, a.position`;
  }

  private buildScope(query: StatsDashboardQueryDto) {
    const filters = this.normalizeFilters(query);
    const params: unknown[] = [filters.yearFrom, filters.yearTo, filters.sourceGroup, filters.basisOfRecord,
      filters.hasImage, filters.search, filters.reserveId, query.className ?? '', query.order ?? '',
      query.family ?? '', query.genus ?? '', query.qualityGrade ?? '',
      query.regions ?? [], query.section === 'comparison' ? [] : query.speciesKeys ?? []];
    return { filters, params, baseCte: this.buildBaseCte(filters.sourceGroup) };
  }

  async getDashboard(query: StatsDashboardQueryDto): Promise<StatsDashboard> {
    const { filters, params, baseCte } = this.buildScope(query);
    const rank = query.rank ?? 'order';
    const taxonomyColumn = { class: 'class_group', order: 'order_name', family: 'family', genus: 'genus_name' }[rank];
    const offset = (Number(query.page ?? 1) - 1) * 50;
    const pagination = 'LIMIT 51 OFFSET $15::int';
    const section = filters.section;

    // Reuse the same filtered GBIF records for every panel on the page.
    const panels = {
      comparison: section === 'comparison' ? this.comparisonSql() : null,
      summary: `
        SELECT
          count(DISTINCT source_table || ':' || species_id) AS total_species,
          count(DISTINCT gbif_occurrence_key) AS total_occurrences,
          count(DISTINCT region) FILTER (WHERE region IS NOT NULL AND region <> '') AS total_regions,
          min(observed_year) FILTER (WHERE observed_year IS NOT NULL) AS earliest_observed_year,
          max(observed_year) FILTER (WHERE observed_year IS NOT NULL) AS latest_observed_year,
          count(DISTINCT gbif_occurrence_key) FILTER (WHERE image_url IS NOT NULL AND image_url <> '') AS image_count,
          count(DISTINCT gbif_occurrence_key) FILTER (
            WHERE latitude IS NOT NULL AND longitude IS NOT NULL AND coalesce(has_geospatial_issue, false) = false
          ) AS valid_coordinates,
          count(DISTINCT gbif_occurrence_key) FILTER (WHERE coalesce(has_geospatial_issue, false) = true) AS geospatial_issues,
          count(DISTINCT gbif_occurrence_key) FILTER (WHERE observed_date IS NULL OR observed_date = '') AS missing_observed_date,
          count(DISTINCT gbif_occurrence_key) FILTER (WHERE image_url IS NOT NULL AND image_url <> '') AS with_images,
          count(DISTINCT gbif_occurrence_key) FILTER (WHERE image_url IS NULL OR image_url = '') AS without_images
        FROM filtered_occurrences`,
      speciesGroups: section === 'composition' ? `
        SELECT
          source_group,
          count(DISTINCT source_table || ':' || species_id) AS species_count,
          count(DISTINCT gbif_occurrence_key) AS occurrence_count
        FROM filtered_occurrences
        GROUP BY source_group
        ORDER BY occurrence_count DESC` : null,
      years: section === 'temporal' ? `
        SELECT
          observed_year,
          count(DISTINCT gbif_occurrence_key) AS occurrence_count,
          count(DISTINCT source_table || ':' || species_id) AS species_count
        FROM filtered_occurrences
        WHERE observed_year IS NOT NULL
        GROUP BY observed_year
        ORDER BY observed_year` : null,
      regions: section === 'composition' ? `
        SELECT
          coalesce(nullif(region, ''), 'Chưa rõ tỉnh') AS region,
          count(DISTINCT gbif_occurrence_key) AS occurrence_count,
          count(DISTINCT source_table || ':' || species_id) AS species_count
        FROM filtered_occurrences
        GROUP BY coalesce(nullif(region, ''), 'Chưa rõ tỉnh')
        ORDER BY occurrence_count DESC, region` : null,
      regionYears: section === 'temporal' ? `WITH
        top_regions AS (
          SELECT coalesce(nullif(region, ''), 'Chưa rõ tỉnh') AS region
          FROM filtered_occurrences
          WHERE observed_year IS NOT NULL AND region IS NOT NULL
          GROUP BY coalesce(nullif(region, ''), 'Chưa rõ tỉnh')
          ORDER BY count(DISTINCT gbif_occurrence_key) DESC
          LIMIT 6
        )
        SELECT
          coalesce(nullif(filtered_occurrences.region, ''), 'Chưa rõ tỉnh') AS region,
          filtered_occurrences.observed_year AS year,
          count(DISTINCT filtered_occurrences.gbif_occurrence_key) AS occurrence_count,
          count(DISTINCT filtered_occurrences.source_table || ':' || filtered_occurrences.species_id) AS species_count
        FROM filtered_occurrences
        JOIN top_regions
          ON top_regions.region = coalesce(nullif(filtered_occurrences.region, ''), 'Chưa rõ tỉnh')
        WHERE filtered_occurrences.observed_year IS NOT NULL
        GROUP BY coalesce(nullif(filtered_occurrences.region, ''), 'Chưa rõ tỉnh'), filtered_occurrences.observed_year
        ORDER BY region ASC, year ASC` : null,
      taxonomy: section === 'taxonomy' ? `
        SELECT '${rank}'::text AS rank, ${taxonomyColumn} AS canonical_name, source_group,
          count(DISTINCT source_table || ':' || species_id) AS species_count,
          count(DISTINCT gbif_occurrence_key) AS occurrence_count,
          count(DISTINCT region) FILTER (WHERE nullif(region, '') IS NOT NULL) AS region_count
        FROM filtered_occurrences
        WHERE nullif(${taxonomyColumn}, '') IS NOT NULL
        GROUP BY ${taxonomyColumn}, source_group
        ORDER BY species_count DESC, occurrence_count DESC, canonical_name, source_group
        ${pagination}` : null,
      basis: section === 'composition' ? `
        SELECT coalesce(nullif(basis_of_record, ''), 'Chưa rõ') AS name,
          count(DISTINCT gbif_occurrence_key) AS count
        FROM filtered_occurrences
        GROUP BY coalesce(nullif(basis_of_record, ''), 'Chưa rõ')
        ORDER BY count DESC, name` : null,
      species: section === 'composition' ? `
        SELECT source_table, species_id, max(vietnamese_name) AS vietnamese_name,
          max(scientific_name) AS scientific_name, max(family) AS family, max(order_name) AS order_name,
          max(source_group) AS source_group, count(DISTINCT gbif_occurrence_key) AS occurrence_count,
          count(DISTINCT nullif(region, '')) AS region_count,
          min(observed_year) AS earliest_observed_year, max(observed_year) AS latest_observed_year
        FROM filtered_occurrences GROUP BY source_table, species_id
        ORDER BY occurrence_count DESC, source_table, species_id
        ${pagination}` : null,
      reserves: section === 'reserves' ? `
        SELECT reserve.source_id, reserve.name, reserve.reserve_type, reserve.province,
          count(DISTINCT occurrence.gbif_occurrence_key) AS occurrence_count,
          count(DISTINCT occurrence.source_table || ':' || occurrence.species_id) AS species_count
        FROM filtered_occurrences AS occurrence
        JOIN nature_reserve_occurrence_matches AS reserve_match
          ON reserve_match.gbif_occurrence_key = occurrence.gbif_occurrence_key
        JOIN nature_reserves AS reserve
          ON reserve.source_id = reserve_match.reserve_source_id
        WHERE $7::text = '' OR reserve.source_id = $7::text
        GROUP BY reserve.source_id, reserve.name, reserve.reserve_type, reserve.province
        ORDER BY species_count DESC, occurrence_count DESC, reserve.name, reserve.source_id
        ${pagination}` : null,
      iucnCategories: section === 'iucn' ? `
        SELECT upper(trim(profile.redlist_category)) AS category,
          count(DISTINCT occurrence.source_table || ':' || occurrence.species_id) AS species_count,
          count(DISTINCT occurrence.gbif_occurrence_key) AS occurrence_count
        FROM filtered_occurrences AS occurrence
        JOIN species_vnredlist_matches AS match
          ON match.source_table = occurrence.source_table
         AND match.species_id = occurrence.species_id
        JOIN vnredlist_profiles AS profile ON profile.profile_id = match.profile_id
        WHERE upper(trim(profile.redlist_category)) IN ('EX', 'EW', 'CR', 'EN', 'VU', 'NT', 'LC', 'DD')
        GROUP BY upper(trim(profile.redlist_category))
        ORDER BY CASE upper(trim(profile.redlist_category))
          WHEN 'EX' THEN 1 WHEN 'EW' THEN 2 WHEN 'CR' THEN 3 WHEN 'EN' THEN 4
          WHEN 'VU' THEN 5 WHEN 'NT' THEN 6 WHEN 'LC' THEN 7 ELSE 8 END` : null,
      iucnSpecies: section === 'iucn' ? `
        SELECT occurrence.source_table, occurrence.species_id,
          max(occurrence.vietnamese_name) AS vietnamese_name,
          max(occurrence.scientific_name) AS scientific_name,
          max(coalesce(nullif(profile.genus, ''), occurrence.genus_name)) AS genus,
          max(occurrence.source_group) AS source_group,
          upper(trim(profile.redlist_category)) AS category,
          max(profile.redlist_criteria) AS criteria,
          count(DISTINCT occurrence.gbif_occurrence_key) AS occurrence_count
        FROM filtered_occurrences AS occurrence
        JOIN species_vnredlist_matches AS match
          ON match.source_table = occurrence.source_table
         AND match.species_id = occurrence.species_id
        JOIN vnredlist_profiles AS profile ON profile.profile_id = match.profile_id
        WHERE upper(trim(profile.redlist_category)) IN ('EX', 'EW', 'CR', 'EN', 'VU', 'NT', 'LC', 'DD')
        GROUP BY occurrence.source_table, occurrence.species_id, upper(trim(profile.redlist_category))
        ORDER BY CASE upper(trim(profile.redlist_category))
          WHEN 'EX' THEN 1 WHEN 'EW' THEN 2 WHEN 'CR' THEN 3 WHEN 'EN' THEN 4
          WHEN 'VU' THEN 5 WHEN 'NT' THEN 6 WHEN 'LC' THEN 7 ELSE 8 END,
          occurrence_count DESC
        LIMIT 120` : null,
      iucnGenera: section === 'iucn' ? `
        SELECT coalesce(nullif(profile.genus, ''), occurrence.genus_name, 'Chưa rõ') AS genus,
          upper(trim(profile.redlist_category)) AS category,
          max(occurrence.source_group) AS source_group,
          count(DISTINCT occurrence.source_table || ':' || occurrence.species_id) AS species_count,
          count(DISTINCT occurrence.gbif_occurrence_key) AS occurrence_count
        FROM filtered_occurrences AS occurrence
        JOIN species_vnredlist_matches AS match
          ON match.source_table = occurrence.source_table
         AND match.species_id = occurrence.species_id
        JOIN vnredlist_profiles AS profile ON profile.profile_id = match.profile_id
        WHERE upper(trim(profile.redlist_category)) IN ('EX', 'EW', 'CR', 'EN', 'VU', 'NT', 'LC', 'DD')
        GROUP BY coalesce(nullif(profile.genus, ''), occurrence.genus_name, 'Chưa rõ'), upper(trim(profile.redlist_category))
        ORDER BY species_count DESC, occurrence_count DESC
        LIMIT 60` : null,
    };
    const columns = Object.entries(panels).map(([key, sql]) =>
      sql
        ? `(SELECT coalesce(json_agg(rows), '[]'::json) FROM (${sql}) rows) AS "${key}"`
        : `'[]'::json AS "${key}"`,
    );
    type PanelData = Record<Exclude<keyof typeof panels, 'comparison'>, StatsRow[]> & {
      comparison: ComparisonRow[];
    };
    if (section === 'comparison') params.push(query.speciesKeys ?? []);
    if (panels.species || panels.taxonomy || panels.reserves) params.push(offset);
    const [data] = await this.prisma.$queryRawUnsafe<PanelData[]>(
      `${baseCte} SELECT ${columns.join(', ')}`,
      ...params,
    );
    const comparison = section === 'comparison' ? compareRegions(data.comparison) : null;
    const [summaryRow] = data.summary;
    return {
      comparison,
      hasNext: [data.species, data.taxonomy, data.reserves].some(rows => rows.length > 50),
      summary: this.mapSummary(summaryRow),
      speciesGroups: this.mapSpeciesGroups(data.speciesGroups),
      occurrencesByYear: this.mapYears(data.years),
      occurrencesByRegion: this.mapRegions(data.regions),
      regionYearBreakdown: this.mapRegionYears(data.regionYears),
      regionGroupBreakdown: [],
      groupSpeciesComposition: [],
      regionSpeciesComposition: [],
      taxonomyHighlights: this.mapTaxonomyHighlights(data.taxonomy.slice(0, 50)),
      basisOfRecord: this.mapNameMetrics(data.basis),
      dataQuality: this.mapDataQuality(summaryRow),
      speciesRanking: this.mapSpeciesRanking(data.species.slice(0, 50)),
      reserveBreakdown: this.mapReserveMetrics(data.reserves.slice(0, 50)),
      iucnCategories: this.mapIucnCategories(data.iucnCategories),
      iucnSpecies: this.mapIucnSpecies(data.iucnSpecies),
      iucnGenera: this.mapIucnGenera(data.iucnGenera),
    };
  }

  private buildBaseCte(sourceGroup: string): string {
    const speciesUnionSql = this.buildSpeciesUnionSql(sourceGroup);

    return `
      WITH species_union AS (
        ${speciesUnionSql}
      ),
      raw_occurrences AS (
        SELECT *
        FROM (
          SELECT
            o.gbif_occurrence_key,
            o.latitude,
            o.longitude,
            o.observed_date,
            o.stats_observed_year AS observed_year,
            o.basis_of_record,
            o.quality_grade,
            o.image_url,
            o.has_geospatial_issue,
            ${VIETNAM_REGION} AS region,
            m.source_table,
            m.species_id
          FROM species_gbif_occurrence_matches m
          JOIN gbif_occurrences o
            ON o.gbif_occurrence_key = m.gbif_occurrence_key
          WHERE o.latitude BETWEEN 8.2 AND 23.5
            AND o.longitude BETWEEN 102.1 AND 109.7
            AND o.latitude IS NOT NULL
            AND o.longitude IS NOT NULL
            AND ${VIETNAM_OCCURRENCE}
        ) occurrence_scope
        WHERE ($1::int IS NULL OR occurrence_scope.observed_year >= $1::int)
          AND ($2::int IS NULL OR occurrence_scope.observed_year <= $2::int)
      ),
      filtered_occurrences AS MATERIALIZED (
        SELECT
          raw_occurrences.*,
          species_union.vietnamese_name,
          species_union.scientific_name,
          species_union.class_group,
          species_union.family,
          species_union.order_name,
          species_union.genus_name,
          species_union.source_group
        FROM raw_occurrences
        JOIN species_union
          ON species_union.source_table = raw_occurrences.source_table
         AND species_union.species_id = raw_occurrences.species_id
        WHERE ($3::text = 'all' OR species_union.source_group = $3::text)
          AND ($4::text = 'all' OR coalesce(nullif(raw_occurrences.basis_of_record, ''), 'Chưa rõ') = $4::text)
          AND ($8::text = '' OR lower(trim(species_union.class_group)) = lower($8::text))
          AND ($9::text = '' OR lower(trim(species_union.order_name)) = lower($9::text))
          AND ($10::text = '' OR lower(trim(species_union.family)) = lower($10::text))
          AND ($11::text = '' OR lower(trim(species_union.genus_name)) = lower($11::text))
          AND ($12::text = '' OR lower(trim(raw_occurrences.quality_grade)) = lower($12::text))
          AND (cardinality($13::text[]) = 0 OR coalesce(nullif(raw_occurrences.region, ''), 'Chưa rõ tỉnh') = ANY($13::text[]))
          AND (cardinality($14::text[]) = 0 OR species_union.source_table || ':' || species_union.species_id = ANY($14::text[]))
          AND (
            $5::text = 'all'
            OR ($5::text = 'true' AND raw_occurrences.image_url IS NOT NULL AND raw_occurrences.image_url <> '')
            OR ($5::text = 'false' AND (raw_occurrences.image_url IS NULL OR raw_occurrences.image_url = ''))
          )
          AND (
            $6::text = ''
            OR concat_ws(' ',
              species_union.species_id,
              species_union.vietnamese_name,
              species_union.scientific_name,
              species_union.class_group,
              species_union.family,
              species_union.order_name,
              species_union.genus_name,
              raw_occurrences.region
            ) ILIKE '%' || $6::text || '%'
          )
          AND (
            $7::text = ''
            OR EXISTS (
              SELECT 1
              FROM nature_reserve_occurrence_matches reserve_filter
              WHERE reserve_filter.gbif_occurrence_key = raw_occurrences.gbif_occurrence_key
                AND reserve_filter.reserve_source_id = $7::text
            )
          )
      )
    `;
  }

  private buildSpeciesUnionSql(sourceGroup: string): string {
    const sources = [
      ['animal_db_vn', 'animal'], ['plant_db_vn', 'plant'], ['insect_db_vn', 'insect'],
      ['fungi_db_vn', 'fungi'], ['algae_db_vn', 'protista'], ['protista_db_vn', 'protista'],
    ];
    return sources.filter(([, group]) => sourceGroup === 'all' || group === sourceGroup)
      .map(([table, group]) => `
        SELECT '${table}'::text AS source_table, species_id, ten_viet_nam AS vietnamese_name,
          ten_latin AS scientific_name, lop_nhom AS class_group, ho AS family, bo AS order_name,
          nullif(split_part(trim(coalesce(ten_latin, '')), ' ', 1), '') AS genus_name,
          '${group}'::text AS source_group
        FROM ${table}`).join(' UNION ALL ');
  }

  private normalizeFilters(query: StatsDashboardQueryDto) {
    const yearFrom = this.parseYear(query.yearFrom);
    const yearTo = this.parseYear(query.yearTo);
    const normalizedYearFrom = yearFrom !== null && yearTo !== null ? Math.min(yearFrom, yearTo) : yearFrom;
    const normalizedYearTo = yearFrom !== null && yearTo !== null ? Math.max(yearFrom, yearTo) : yearTo;

    return {
      section:
        query.section === 'temporal' ||
        query.section === 'taxonomy' ||
        query.section === 'reserves' ||
        query.section === 'comparison' ||
        query.section === 'iucn'
          ? query.section
          : 'composition',
      yearFrom: normalizedYearFrom,
      yearTo: normalizedYearTo,
      sourceGroup: query.sourceGroup && query.sourceGroup !== 'all' ? query.sourceGroup : 'all',
      basisOfRecord: query.basisOfRecord?.trim() || 'all',
      hasImage: query.hasImage === 'true' || query.hasImage === 'false' ? query.hasImage : 'all',
      search: query.search?.trim() || '',
      reserveId: query.reserveId?.trim() || '',
    };
  }

  private parseYear(value: string | undefined): number | null {
    if (value === undefined || value === null || String(value).trim() === '') {
      return null;
    }

    const parsed = Number(value);
    return Number.isFinite(parsed) ? Math.floor(parsed) : null;
  }

  private mapSummary(row: StatsRow | undefined): StatsSummary {
    return {
      totalSpecies: this.toNumber(row?.total_species),
      totalOccurrences: this.toNumber(row?.total_occurrences),
      totalRegions: this.toNumber(row?.total_regions),
      earliestObservedYear: this.toNullableNumber(row?.earliest_observed_year),
      latestObservedYear: this.toNullableNumber(row?.latest_observed_year),
      imageCount: this.toNumber(row?.image_count),
    };
  }

  private mapSpeciesGroups(rows: StatsRow[]): StatsGroupMetric[] {
    return rows.map((row) => {
      const key = String(row.source_group ?? 'unknown');
      return {
        key,
        label: SOURCE_GROUP_LABELS[key] ?? SOURCE_GROUP_LABELS.unknown,
        speciesCount: this.toNumber(row.species_count),
        occurrenceCount: this.toNumber(row.occurrence_count),
      };
    });
  }

  private mapYears(rows: StatsRow[]): StatsYearMetric[] {
    return rows.map((row) => ({
      year: this.toNumber(row.observed_year),
      occurrenceCount: this.toNumber(row.occurrence_count),
      speciesCount: this.toNumber(row.species_count),
    }));
  }

  private mapRegions(rows: StatsRow[]): StatsRegionMetric[] {
    return rows.map((row) => ({
      region: String(row.region ?? 'Chưa rõ tỉnh'),
      occurrenceCount: this.toNumber(row.occurrence_count),
      speciesCount: this.toNumber(row.species_count),
    }));
  }

  private mapRegionYears(rows: StatsRow[]): StatsRegionYearMetric[] {
    return rows.map((row) => ({
      region: String(row.region ?? 'Chưa rõ tỉnh'),
      year: this.toNumber(row.year),
      occurrenceCount: this.toNumber(row.occurrence_count),
      speciesCount: this.toNumber(row.species_count),
    }));
  }

  private mapTaxonomyHighlights(rows: StatsRow[]): StatsTaxonomyMetric[] {
    return rows.map((row) => {
      const rank = String(row.rank ?? 'unknown');
      const sourceGroup = String(row.source_group ?? 'unknown');

      return {
        rank,
        rankLabel: TAXONOMY_RANK_LABELS[rank] ?? rank,
        canonicalName: String(row.canonical_name ?? 'Chưa rõ'),
        vietnameseName: this.toNullableString(row.vietnamese_name),
        sourceGroup,
        sourceGroupLabel: SOURCE_GROUP_LABELS[sourceGroup] ?? SOURCE_GROUP_LABELS.unknown,
        occurrenceCount: this.toNumber(row.occurrence_count),
        speciesCount: this.toNumber(row.species_count),
        regionCount: this.toNumber(row.region_count),
      };
    });
  }

  private mapNameMetrics(rows: StatsRow[]): StatsNameMetric[] {
    return rows.map((row) => ({
      name: String(row.name ?? 'Chưa rõ'),
      count: this.toNumber(row.count),
    }));
  }

  private mapDataQuality(row: StatsRow | undefined): StatsDataQuality {
    return {
      validCoordinates: this.toNumber(row?.valid_coordinates),
      geospatialIssues: this.toNumber(row?.geospatial_issues),
      missingObservedDate: this.toNumber(row?.missing_observed_date),
      withImages: this.toNumber(row?.with_images),
      withoutImages: this.toNumber(row?.without_images),
    };
  }

  private mapSpeciesRanking(rows: StatsRow[]): StatsSpeciesRanking[] {
    return rows.map((row) => ({
      sourceTable: String(row.source_table),
      speciesId: String(row.species_id),
      vietnameseName: this.toNullableString(row.vietnamese_name),
      scientificName: this.toNullableString(row.scientific_name),
      family: this.toNullableString(row.family),
      orderName: this.toNullableString(row.order_name),
      sourceGroup: String(row.source_group ?? 'unknown'),
      occurrenceCount: this.toNumber(row.occurrence_count),
      regionCount: this.toNumber(row.region_count),
      earliestObservedYear: this.toNullableNumber(row.earliest_observed_year),
      latestObservedYear: this.toNullableNumber(row.latest_observed_year),
      detailUrl: `/species/${encodeURIComponent(String(row.source_table))}/${encodeURIComponent(String(row.species_id))}`,
    }));
  }

  private mapReserveMetrics(rows: StatsRow[]): StatsReserveMetric[] {
    return rows.map((row) => ({
      sourceId: String(row.source_id),
      name: String(row.name ?? 'Chưa rõ khu bảo tồn'),
      reserveType: this.toNullableString(row.reserve_type),
      province: this.toNullableString(row.province),
      occurrenceCount: this.toNumber(row.occurrence_count),
      speciesCount: this.toNumber(row.species_count),
    }));
  }

  private mapIucnCategories(rows: StatsRow[]): StatsIucnCategoryMetric[] {
    return rows.map((row) => {
      const category = String(row.category ?? 'DD');

      return {
        category,
        label: IUCN_CATEGORY_LABELS[category] ?? category,
        speciesCount: this.toNumber(row.species_count),
        occurrenceCount: this.toNumber(row.occurrence_count),
      };
    });
  }

  private mapIucnSpecies(rows: StatsRow[]): StatsIucnSpeciesMetric[] {
    return rows.map((row) => {
      const sourceTable = String(row.source_table);
      const speciesId = String(row.species_id);
      const sourceGroup = String(row.source_group ?? 'unknown');

      return {
        sourceTable,
        speciesId,
        vietnameseName: this.toNullableString(row.vietnamese_name),
        scientificName: this.toNullableString(row.scientific_name),
        genus: this.toNullableString(row.genus),
        sourceGroup,
        sourceGroupLabel: SOURCE_GROUP_LABELS[sourceGroup] ?? SOURCE_GROUP_LABELS.unknown,
        category: String(row.category ?? 'DD'),
        criteria: this.toNullableString(row.criteria),
        occurrenceCount: this.toNumber(row.occurrence_count),
        detailUrl: `/species/${encodeURIComponent(sourceTable)}/${encodeURIComponent(speciesId)}`,
      };
    });
  }

  private mapIucnGenera(rows: StatsRow[]): StatsIucnGenusMetric[] {
    return rows.map((row) => {
      const sourceGroup = String(row.source_group ?? 'unknown');

      return {
        genus: String(row.genus ?? 'Chưa rõ'),
        category: String(row.category ?? 'DD'),
        sourceGroup,
        sourceGroupLabel: SOURCE_GROUP_LABELS[sourceGroup] ?? SOURCE_GROUP_LABELS.unknown,
        speciesCount: this.toNumber(row.species_count),
        occurrenceCount: this.toNumber(row.occurrence_count),
      };
    });
  }

  private toNumber(value: string | number | bigint | null | undefined): number {
    return Number(value ?? 0);
  }

  private toNullableNumber(value: string | number | bigint | null | undefined): number | null {
    return value === null || value === undefined ? null : Number(value);
  }

  private toNullableString(value: string | number | bigint | null | undefined): string | null {
    return value === null || value === undefined ? null : String(value);
  }
}
