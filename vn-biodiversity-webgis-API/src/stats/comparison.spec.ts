import { describe, expect, it } from '@jest/globals';
import { compareRegions, estimate } from './comparison';

describe('Species and region comparisons', () => {
  it('distinguishes no sample from zero observations', () => {
    expect(estimate(0, 0)).toEqual({ count: 0, total: 0, percent: null, lower: null, upper: null });
    expect(estimate(0, 10).upper).toBeCloseTo(27.753, 2);
    expect(estimate(10, 10).upper).toBeCloseTo(100);
  });

  it('uses a Wilson interval for a small sample', () => {
    const sample = estimate(5, 10);
    expect(sample.percent).toBe(50);
    expect(sample.lower).toBeCloseTo(23.66);
    expect(sample.upper).toBeCloseTo(76.34);
  });

  it('compares unique group counts across regions even when two species share a record', () => {
    const rows = ['A', 'B'].flatMap(species_key => [
      { species_key, name: species_key, region: 'North', region_total: 10, species_count: 2, selected_total: 4, occurrence_count: 3 },
      { species_key, name: species_key, region: 'South', region_total: 10, species_count: 0, selected_total: 0, occurrence_count: 0 },
    ]);
    const result = compareRegions(rows);
    expect(result.regions.map(group => group.difference)).toEqual([0, -40]);
    expect(result.species[0].cells.map(cell => cell.count)).toEqual([3, 0]);
    expect(result.regions[0].estimate.count).toBe(4);
  });
});
