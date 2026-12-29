import { catalogRevision } from '../common/utils/catalog-revision';
import { BadRequestException, Injectable } from '@nestjs/common';
import type { StatsDashboardQueryDto } from './dto/stats-query.dto';
import { StatsRepository } from './stats.repository';
import type { StatsDashboard, StatsSummary } from './types/stats-dashboard.type';
import { stableCacheKey, TtlCache } from '../common/utils/ttl-cache.util';

@Injectable()
export class StatsService {
  private readonly reserveCache = new TtlCache<{ sourceId: string; name: string }[]>(300_000, 1);
  private readonly regionCache = new TtlCache<string[]>(900_000, 2);
  private readonly dashboardCache = new TtlCache<StatsDashboard>(900_000, 120);
  private readonly summaryCache = new TtlCache<StatsSummary>(900_000, 80);

  constructor(private readonly statsRepository: StatsRepository) {}

  async getSummary(query: StatsDashboardQueryDto) {
    const normalizedQuery = await this.normalizeQuery(query);
    const cacheKey = this.summaryKey(normalizedQuery);

    return this.summaryCache.getOrSet(cacheKey, () => this.statsRepository.getSummary(normalizedQuery));
  }

  async getDashboard(query: StatsDashboardQueryDto) {
    const normalizedQuery = await this.normalizeQuery(query);
    const cacheKey = stableCacheKey('stats:dashboard', { catalogRevision, normalizedQuery });

    return this.dashboardCache.getOrSet(cacheKey, async () => {
      const dashboard = await this.statsRepository.getDashboard(normalizedQuery);
      this.summaryCache.set(this.summaryKey(normalizedQuery), dashboard.summary);
      return dashboard;
    });
  }

  private summaryKey(query: StatsDashboardQueryDto) {
    const { rank, page, section, ...filters } = query;
    if (section === 'comparison') filters.speciesKeys = [];
    return stableCacheKey('stats:summary', { catalogRevision, filters });
  }

  getRegionOptions() {
    return this.regionCache.getOrSet(String(catalogRevision), () => this.statsRepository.getRegionOptions());
  }

  getReserveOptions() {
    return this.reserveCache.getOrSet('options', () => this.statsRepository.getReserveOptions());
  }

  private async normalizeQuery(query: StatsDashboardQueryDto): Promise<StatsDashboardQueryDto> {
    const value = (input?: string) => {
      if (input === undefined) return '';
      if (typeof input !== 'string' || input.length > 500) throw new BadRequestException('Bộ lọc không hợp lệ.');
      return input.trim();
    };
    const list = (input?: string[]) => {
      const items = Array.isArray(input) ? input : input ? [input] : [];
      if (items.length > 20) throw new BadRequestException('Chọn tối đa 20 loài và 20 vùng.');
      return [...new Set(items.map(value).filter(Boolean))];
    };
    if ((query.section && !['composition','temporal','taxonomy','reserves','iucn','comparison'].includes(query.section)) ||
        (query.sourceGroup && !['all','animal','insect','plant','fungi','protista'].includes(query.sourceGroup)) ||
        (query.hasImage && !['all','true','false'].includes(query.hasImage))) {
      throw new BadRequestException('Bộ lọc thống kê không hợp lệ.');
    }
    if (query.rank && !['class', 'order', 'family', 'genus'].includes(query.rank)) {
      throw new BadRequestException('Bậc phân loại không hợp lệ.');
    }
    if (query.page && (typeof query.page !== 'string' || !/^\d{1,6}$/.test(query.page) || Number(query.page) < 1)) {
      throw new BadRequestException('Trang không hợp lệ.');
    }
    for (const year of [value(query.yearFrom), value(query.yearTo)]) {
      if (year && (!/^\d{4}$/.test(year) || +year < 1500 || +year > 2100)) {
        throw new BadRequestException('Năm phải nằm trong khoảng 1500–2100.');
      }
    }
    const regions = list(query.regions);
    if (regions.length) {
      const options = await this.getRegionOptions();
      if (regions.some(region => !options.includes(region))) {
        throw new BadRequestException('Chỉ chọn các tỉnh, thành có ghi nhận tại Việt Nam.');
      }
    }
    return {
      regions,
      speciesKeys: list(query.speciesKeys),
      className: value(query.className),
      order: value(query.order),
      family: value(query.family),
      genus: value(query.genus),
      qualityGrade: value(query.qualityGrade),
      rank: query.rank || 'order',
      page: query.page || '1',
      section: query.section || 'composition',
      basisOfRecord: value(query.basisOfRecord) || 'all',
      hasImage: query.hasImage || 'all',
      sourceGroup: query.sourceGroup || 'all',
      yearFrom: value(query.yearFrom) || '',
      yearTo: value(query.yearTo) || '',
      search: value(query.search) || '',
      reserveId: value(query.reserveId) || '',
    };
  }
}
