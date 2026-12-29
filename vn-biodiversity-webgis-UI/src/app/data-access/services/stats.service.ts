import { HttpParams } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { API_ENDPOINTS } from '../../core/api/api-endpoints';
import { HttpApiService } from '../../core/api/http-api.service';
import type { StatsDashboardQueryDto } from '../dto/stats-query.dto';
import type { StatsDashboard, StatsSummary } from '../models/stats.model';


@Injectable({
  providedIn: 'root',
})
export class StatsService {
  private readonly api = inject(HttpApiService);
  getSummary(query: StatsDashboardQueryDto = {}) {
    return this.api.get<StatsSummary>(API_ENDPOINTS.statsSummary, this.buildParams(query));
  }

  getDashboard(query: StatsDashboardQueryDto = {}) {
    return this.api.get<StatsDashboard>(API_ENDPOINTS.statsDashboard, this.buildParams(query));
  }

  getRegionOptions() {
    return this.api.get<string[]>('/stats/region-options');
  }

  getReserveOptions() {
    return this.api.get<Array<{ sourceId: string; name: string }>>(API_ENDPOINTS.statsReserveOptions);
  }

  private buildParams(query: StatsDashboardQueryDto): HttpParams {
    let params = new HttpParams();

    if (query.section) {
      params = params.set('section', query.section);
    }

    if (query.sourceGroup && query.sourceGroup !== 'all') {
      params = params.set('sourceGroup', query.sourceGroup);
    }

    if (query.yearFrom) {
      params = params.set('yearFrom', query.yearFrom);
    }

    if (query.yearTo) {
      params = params.set('yearTo', query.yearTo);
    }

    if (query.basisOfRecord && query.basisOfRecord !== 'all') {
      params = params.set('basisOfRecord', query.basisOfRecord);
    }

    if (query.hasImage && query.hasImage !== 'all') {
      params = params.set('hasImage', query.hasImage);
    }

    if (query.search?.trim()) {
      params = params.set('search', query.search.trim());
    }

    if (query.reserveId?.trim()) {
      params = params.set('reserveId', query.reserveId.trim());
    }

    for (const key of ['className', 'order', 'family', 'genus', 'qualityGrade', 'rank', 'page'] as const) {
      const value = query[key]?.trim();
      if (value) params = params.set(key, value);
    }
    for (const key of ['regions', 'speciesKeys'] as const) {
      for (const value of query[key] ?? []) params = params.append(key, value);
    }
    return params;
  }
}
