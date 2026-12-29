export interface Estimate {
  count: number;
  total: number;
  percent: number | null;
  lower: number | null;
  upper: number | null;
}

// Wilson score interval for the proportion of distinct records in the selected sample.
export function estimate(count: number, total: number): Estimate {
  if (!total) return { count, total, percent: null, lower: null, upper: null };
  const proportion = count / total;
  const z = 1.959963984540054;
  const adjustment = z * z / total;
  const center = (proportion + adjustment / 2) / (1 + adjustment);
  const radius = z * Math.sqrt((proportion * (1 - proportion) + adjustment / 4) / total) / (1 + adjustment);
  return {
    count, total, percent: 100 * proportion,
    lower: 100 * Math.max(0, center - radius),
    upper: 100 * Math.min(1, center + radius),
  };
}

export interface ComparisonRow {
  region: string;
  region_total: number;
  selected_total: number;
  species_count: number;
  species_key: string;
  name: string;
  occurrence_count: number;
  available_species?: number;
  available_regions?: number;
}

export function compareRegions(rows: ComparisonRow[]) {
  const groups = new Map<string, { region: string; speciesCount: number; estimate: Estimate }>();
  const species = new Map<string, { key: string; name: string; cells: Estimate[] }>();
  for (const row of rows) {
    const total = Number(row.region_total);
    groups.set(row.region, {
      region: row.region, speciesCount: Number(row.species_count),
      estimate: estimate(Number(row.selected_total), total),
    });
    const item = species.get(row.species_key) ?? { key: row.species_key, name: row.name, cells: [] };
    item.cells.push(estimate(Number(row.occurrence_count), total));
    species.set(row.species_key, item);
  }
  const regions = [...groups.values()];
  const reference = regions[0]?.estimate.percent;
  return {
    availableSpecies: Number(rows[0]?.available_species ?? species.size),
    availableRegions: Number(rows[0]?.available_regions ?? regions.length),
    regions: regions.map(group => ({
      ...group,
      difference: reference == null || group.estimate.percent == null ? null : group.estimate.percent - reference,
    })),
    species: [...species.values()],
  };
}
