import type { Subscription } from 'rxjs';
import { SpeciesService } from '../../data-access/services/species.service';
import type { SpeciesSearchItem } from '../../data-access/models/species.model';
import type { Estimate } from '../../data-access/models/stats.model';
import { DecimalPipe, isPlatformBrowser, NgTemplateOutlet } from '@angular/common';
import { Component, computed, DestroyRef, inject, PLATFORM_ID, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import type {
  StatsDashboard,
  StatsGroupMetric,
  StatsIucnCategoryMetric,
  StatsIucnGenusMetric,
  StatsIucnSpeciesMetric,
  StatsRegionGroupMetric,
  StatsRegionMetric,
  StatsRegionYearMetric,
  StatsReserveMetric,
  StatsSpeciesRanking,
  StatsSpeciesShareMetric,
  StatsYearMetric,
} from '../../data-access/models/stats.model';
import type { StatsDashboardQueryDto } from '../../data-access/dto/stats-query.dto';
import { StatsService } from '../../data-access/services/stats.service';
import { CredentialsFooterComponent } from '../../shared/components/credentials-footer/credentials-footer.component';
import {
  DashboardMetricItem,
  DashboardMetricStripComponent,
} from '../../shared/components/dashboard-metric-strip/dashboard-metric-strip.component';
import { SiteHeaderComponent } from '../../shared/components/site-header/site-header.component';
import {
  ChartMetricItem,
  donutMetricBackground as buildDonutMetricBackground,
  metricColor as chartMetricColor,
  roundPercent as calculatePercent,
  withRemainderMetric as appendRemainderMetric,
} from '../../shared/utils/chart-metric.util';
import { FOOTER_CREDENTIAL_LINKS, VNSC_LOGO_SRC } from '../home/home.data';

type SourceGroupFilter = NonNullable<StatsDashboardQueryDto['sourceGroup']>;
type ImageFilter = NonNullable<StatsDashboardQueryDto['hasImage']>;
type DonutMetric = ChartMetricItem;
type RegionYearGroup = {
  region: string;
  totalOccurrence: number;
  totalSpecies: number;
  years: StatsRegionYearMetric[];
};
type DashboardSection = NonNullable<StatsDashboardQueryDto['section']>;
type TaxonomyGroupKey = Exclude<SourceGroupFilter, 'all'>;
type TaxonomyMatrixRow = {
  orderName: string;
  totalSpecies: number;
  cells: Partial<Record<TaxonomyGroupKey, StatsDashboard['taxonomyHighlights'][number]>>;
};

@Component({
  selector: 'app-statistics-page',
  imports: [
    DecimalPipe,
    NgTemplateOutlet,
    FormsModule,
    RouterLink,
    DashboardMetricStripComponent,
    SiteHeaderComponent,
    CredentialsFooterComponent,
  ],
  templateUrl: './statistics.page.html',
  styleUrl: './statistics.page.css',
})
export class StatisticsPage {
  private readonly statsService = inject(StatsService);
  private readonly destroyRef = inject(DestroyRef);
  private readonly platformId = inject(PLATFORM_ID);
  private readonly isBrowser = isPlatformBrowser(this.platformId);
  private loadRequestId = 0;
  private dashboardRequest?: Subscription;

  readonly dashboard = signal<StatsDashboard | null>(null);
  readonly isLoading = signal(true);
  readonly errorMessage = signal<string | null>(null);

  readonly sourceGroup = signal<SourceGroupFilter>('all');
  readonly appliedSourceGroup = signal<SourceGroupFilter>('all');
  readonly yearFrom = signal('');
  readonly yearTo = signal('');
  readonly basisOfRecord = signal('all');
  readonly hasImage = signal<ImageFilter>('all');
  readonly search = signal('');
  private readonly speciesService = inject(SpeciesService);
  readonly regionOptions = signal<string[]>([]);
  readonly regions = signal<string[]>([]);
  readonly species = signal<SpeciesSearchItem[]>([]);
  readonly speciesOptions = signal<SpeciesSearchItem[]>([]);
  readonly speciesMessage = signal('');
  readonly speciesPage = signal(1);
  readonly speciesTotalPages = signal(1);
  readonly speciesTotal = signal(0);
  readonly speciesBusy = signal(false);
  readonly speciesPanelOpen = signal(false);
  private speciesRequest?: Subscription;
  readonly comparisonMetric = signal<'count' | 'share' | 'presence'>('count');
  readonly showIntervals = signal(false);
  readonly appliedComparison = signal('');
  readonly appliedManualSpecies = signal(false);
  readonly rank = signal<NonNullable<StatsDashboardQueryDto['rank']>>('order');
  readonly rankNames = { class: 'Lớp', order: 'Bộ', family: 'Họ', genus: 'Chi' };
  readonly page = signal(1);
  readonly taxonomyFilters = [
    { key: 'className', label: 'Lớp' }, { key: 'order', label: 'Bộ' },
    { key: 'family', label: 'Họ' }, { key: 'genus', label: 'Chi' },
    { key: 'qualityGrade', label: 'Chất lượng ghi nhận' },
  ] as const;
  filters = { className: '', order: '', family: '', genus: '', qualityGrade: '' };
  speciesTerm = '';
  readonly reserveId = signal('');
  readonly reserveOptions = signal<Array<{ sourceId: string; name: string }>>([]);
  readonly reserveName = computed(() =>
    this.reserveOptions().find(item => item.sourceId === this.reserveId())?.name ?? '');
  readonly basisOptions = signal<string[]>([]);
  readonly activeSection = signal<DashboardSection>('composition');
  readonly displayedSection = signal<DashboardSection>('composition');
  readonly selectedIucnCategory = signal('all');
  readonly activeTab = signal<'overview' | 'group-detail'>('overview');
  readonly groupVisualMode = signal<'bar' | 'donut'>('bar');
  protected readonly footerLinks = FOOTER_CREDENTIAL_LINKS;
  protected readonly vnscLogoSrc = VNSC_LOGO_SRC;

  readonly recentYears = computed(() => this.dashboard()?.occurrencesByYear.slice(-32) ?? []);
  readonly maxYearOccurrence = computed(() => Math.max(1, ...this.recentYears().map((item) => item.occurrenceCount)));
  readonly maxRegionOccurrence = computed(() =>
    Math.max(1, ...(this.dashboard()?.occurrencesByRegion.map((item) => item.occurrenceCount) ?? [1])),
  );
  readonly maxBasisCount = computed(() =>
    Math.max(1, ...(this.dashboard()?.basisOfRecord.map((item) => item.count) ?? [1])),
  );
  readonly speciesGroupTotal = computed(() =>
    (this.dashboard()?.speciesGroups ?? []).reduce((total, item) => total + item.speciesCount, 0),
  );
  readonly regionBreakdown = computed(() => this.buildRegionBreakdown(this.dashboard()?.regionGroupBreakdown ?? []));
  readonly regionSpeciesComposition = computed(() =>
    this.buildSpeciesShareGroups(this.dashboard()?.regionSpeciesComposition ?? [], 'region'),
  );
  readonly regionYearGroups = computed(() => this.buildRegionYearGroups(this.dashboard()?.regionYearBreakdown ?? []));
  readonly maxRegionYearOccurrence = computed(() =>
    Math.max(1, ...this.regionYearGroups().flatMap((group) => group.years.map((year) => year.occurrenceCount))),
  );
  readonly taxonomyColumns: ReadonlyArray<{ key: TaxonomyGroupKey; label: string }> = [
    { key: 'animal', label: 'Động vật' },
    { key: 'plant', label: 'Thực vật' },
    { key: 'insect', label: 'Côn trùng' },
    { key: 'fungi', label: 'Nấm' },
    { key: 'protista', label: 'Nguyên sinh & tảo' },
  ];
  readonly taxonomyMatrixRows = computed<TaxonomyMatrixRow[]>(() => {
    const rows = new Map<string, TaxonomyMatrixRow>();

    for (const metric of this.dashboard()?.taxonomyHighlights ?? []) {
      const key = metric.sourceGroup as TaxonomyGroupKey;
      const row = rows.get(metric.canonicalName) ?? {
        orderName: metric.canonicalName,
        totalSpecies: 0,
        cells: {},
      };

      row.cells[key] = metric;
      row.totalSpecies += metric.speciesCount;
      rows.set(metric.canonicalName, row);
    }

    return Array.from(rows.values()).sort((left, right) => right.totalSpecies - left.totalSpecies);
  });
  readonly maxTaxonomySpecies = computed(() =>
    Math.max(1, ...this.taxonomyMatrixRows().flatMap((row) => Object.values(row.cells).map((cell) => cell?.speciesCount ?? 0))),
  );
  readonly visibleIucnSpecies = computed(() => this.filterIucnItems(this.dashboard()?.iucnSpecies ?? []));
  readonly visibleIucnGenera = computed(() => this.filterIucnItems(this.dashboard()?.iucnGenera ?? []));
  readonly selectedGroupLabel = computed(() => this.resolveGroupLabel(this.appliedSourceGroup()));
  readonly isGroupFiltered = computed(() => this.appliedSourceGroup() !== 'all');
  readonly speciesDonutItems = computed(() => this.buildSpeciesDonut(this.dashboard()?.speciesRanking ?? []));
  readonly regionDonutItems = computed(() => this.buildRegionDonut(this.dashboard()?.occurrencesByRegion ?? []));
  readonly summaryMetrics = computed<DashboardMetricItem[]>(() => {
    const summary = this.dashboard()?.summary;

    if (!summary) {
      return [];
    }

    return [
      { label: 'Tổng số loài', value: summary.totalSpecies },
      { label: 'Occurrence', value: summary.totalOccurrences },
      { label: 'Tỉnh, thành ghi nhận', value: summary.totalRegions },
      { label: 'Occurrence có ảnh', value: summary.imageCount },
    ];
  });

  constructor() {
    if (this.isBrowser) {
      this.loadDashboard();
      this.statsService.getRegionOptions().pipe(takeUntilDestroyed(this.destroyRef))
        .subscribe({ next: items => this.regionOptions.set(items), error: () => this.errorMessage.set('Không tải được danh sách vùng.') });
      this.statsService
        .getReserveOptions()
        .pipe(takeUntilDestroyed(this.destroyRef))
        .subscribe({ next: (items) => this.reserveOptions.set(items) });
      return;
    }

    this.isLoading.set(false);
  }

  findSpecies(page = 1) {
    this.speciesPanelOpen.set(true);
    this.speciesRequest?.unsubscribe();
    this.speciesMessage.set('');
    this.speciesBusy.set(true);
    this.speciesRequest = this.speciesService.search({
      q: this.speciesTerm, limit: 24, page,
      sourceTable: this.sourceGroup() === 'all' || this.sourceGroup() === 'protista' ? undefined : this.sourceGroup() + '_db_vn',
      kingdom: this.sourceGroup() === 'protista' ? 'protista' : undefined,
      className: this.filters.className, order: this.filters.order, family: this.filters.family, genus: this.filters.genus,
    }).pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: result => {
          this.speciesPage.set(result.page);
          this.speciesTotalPages.set(result.totalPages);
          this.speciesTotal.set(result.total);
          this.speciesBusy.set(false);
          this.speciesOptions.set(result.items);
          if (!result.items.length) this.speciesMessage.set('Không tìm thấy loài.');
        },
        error: () => {
          this.speciesBusy.set(false);
          this.speciesMessage.set('Không tải được danh sách loài.');
        },
      });
  }

  addSpecies(key: string) {
    const item = this.speciesOptions().find(row => this.speciesKey(row) === key);
    if (item && this.species().length < 20 && !this.species().some(row => this.speciesKey(row) === key)) {
      this.species.update(items => [...items, item]);
    }
  }

  speciesKey(item: SpeciesSearchItem) {
    return item.sourceTable + ':' + item.speciesId;
  }

  removeSpecies(item: SpeciesSearchItem) {
    this.species.update(items => items.filter(row => row !== item));
  }

  removeRegion(region: string) {
    this.regions.update(items => items.filter(row => row !== region));
  }

  addRegion(region: string) {
    if (region && !this.regions().includes(region) && this.regions().length < 20) {
      this.regions.update(items => [...items, region]);
    }
  }

  toggleComparisonSpecies(item: SpeciesSearchItem, selected: boolean) {
    if (selected) this.addSpecies(this.speciesKey(item));
    else this.removeSpecies(item);
  }

  isSpeciesSelected(item: SpeciesSearchItem) {
    return this.species().some(row => this.speciesKey(row) === this.speciesKey(item));
  }

  cellLabel(cell: Estimate) {
    if (!cell.total) return 'Không có mẫu';
    if (this.comparisonMetric() === 'presence') return cell.count ? 'Có ghi nhận' : 'Chưa ghi nhận';
    if (this.comparisonMetric() === 'share') return cell.percent! < 0.1 && cell.percent! > 0 ? '<0.1%' : cell.percent!.toFixed(1) + '%';
    return cell.count.toLocaleString('vi-VN');
  }

  comparisonColor(cell: Estimate) {
    if (!cell.total || !cell.count) return 'transparent';
    const strength = this.comparisonMetric() === 'share' ? Math.min(1, cell.percent! / 15) :
      this.comparisonMetric() === 'presence' ? 0.5 : Math.min(1, Math.log10(cell.count + 1) / 4);
    return 'rgba(31, 122, 78, ' + (0.08 + strength * 0.26) + ')';
  }

  comparisonName(item: { key: string; name: string }) {
    if (item.name && item.name !== item.key && !item.key.endsWith(':' + item.name)) {
      return item.name;
    }
    const selected = this.species().find(species => this.speciesKey(species) === item.key);
    return selected?.scientificName || selected?.vietnameseName || 'Chưa rõ tên loài';
  }

  formatEstimate(estimate: Estimate) {
    if (estimate.percent == null) return 'Không có mẫu';
    const share = estimate.percent > 0 && estimate.percent < 0.05 ? '<0.1' : estimate.percent.toFixed(1);
    return `${share}% (${estimate.lower?.toFixed(1)}–${estimate.upper?.toFixed(1)}%)`;
  }

  loadDashboard(page = 1): void {
    if (!this.isBrowser) {
      return;
    }

    this.isLoading.set(true);
    this.errorMessage.set(null);
    const requestId = ++this.loadRequestId;
    const appliedSourceGroup = this.sourceGroup();
    const manual = this.species().length > 0;
    const scope = [
      this.resolveGroupLabel(appliedSourceGroup),
      ...this.taxonomyFilters.filter(field => this.filters[field.key]).map(field => field.label + ' ' + this.filters[field.key]),
      this.yearFrom() || this.yearTo() ? 'Năm ' + (this.yearFrom() || 'đầu dữ liệu') + ' – ' + (this.yearTo() || 'mới nhất') : 'Toàn bộ thời gian',
      this.reserveName(),
      this.basisOfRecord() !== 'all' ? this.basisLabel(this.basisOfRecord()) : '',
      this.hasImage() === 'true' ? 'Có ảnh' : this.hasImage() === 'false' ? 'Chưa có ảnh' : '',
      this.search() ? 'Từ khóa “' + this.search() + '”' : '',
    ].filter(Boolean).join(' · ');

    this.dashboardRequest?.unsubscribe();
    this.dashboardRequest = this.statsService
      .getDashboard({
        ...this.filters,
        regions: this.regions(),
        speciesKeys: this.species().map(item => this.speciesKey(item)),
        rank: this.rank(),
        page: String(page),
        section: this.activeSection(),
        sourceGroup: appliedSourceGroup,
        yearFrom: String(this.yearFrom() ?? '').trim(),
        yearTo: String(this.yearTo() ?? '').trim(),
        basisOfRecord: this.basisOfRecord(),
        hasImage: this.hasImage(),
        search: this.search(),
        reserveId: this.reserveId(),
      })
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (dashboard) => {
          if (requestId !== this.loadRequestId) {
            return;
          }

          this.appliedComparison.set(scope);
          this.appliedManualSpecies.set(manual);
          this.page.set(page);
          this.displayedSection.set(this.activeSection());
          this.dashboard.set(dashboard);
          if (dashboard.basisOfRecord.length) {
            this.basisOptions.update(options => [...new Set([...options, ...dashboard.basisOfRecord.map(item => item.name)])]);
          }
          this.appliedSourceGroup.set(appliedSourceGroup);
          this.isLoading.set(false);
        },
        error: () => {
          if (requestId !== this.loadRequestId) {
            return;
          }

          this.dashboard.set(null);
          this.errorMessage.set('Không tải được dữ liệu thống kê. Kiểm tra bộ lọc và thử lại.');
          this.isLoading.set(false);
        },
      });
  }

  clearFilters(): void {
    this.sourceGroup.set('all');
    this.yearFrom.set('');
    this.yearTo.set('');
    this.basisOfRecord.set('all');
    this.hasImage.set('all');
    this.search.set('');
    this.reserveId.set('');
    this.filters = { className: '', order: '', family: '', genus: '', qualityGrade: '' };
    this.regions.set([]);
    this.species.set([]);
    this.speciesOptions.set([]);
    this.speciesTerm = '';
    this.speciesMessage.set('');
    this.selectedIucnCategory.set('all');
    this.loadDashboard();
  }

  updateSourceGroup(value: string): void {
    this.sourceGroup.set(value as SourceGroupFilter);
  }

  updateHasImage(value: string): void {
    this.hasImage.set(value as ImageFilter);
  }

  updateBasisOfRecord(value: string): void {
    this.basisOfRecord.set(value);
  }

  updateYearFrom(value: string | number | null): void {
    this.yearFrom.set(value === null ? '' : String(value));
  }

  updateYearTo(value: string | number | null): void {
    this.yearTo.set(value === null ? '' : String(value));
  }

  updateSearch(value: string): void {
    this.search.set(value);
  }

  updateReserve(value: string): void {
    this.reserveId.set(value);
  }

  setSection(section: DashboardSection): void {
    if (this.activeSection() === section) {
      return;
    }

    this.activeSection.set(section);
    this.activeTab.set('overview');
    this.loadDashboard();
  }

  setGroupVisualMode(mode: 'bar' | 'donut'): void {
    this.groupVisualMode.set(mode);
  }

  filterBySourceGroup(group: StatsGroupMetric): void {
    this.sourceGroup.set(group.key as SourceGroupFilter);
    this.loadDashboard();
  }

  filterByYear(year: number): void {
    const value = String(year);
    const isSelected = this.yearFrom() === value && this.yearTo() === value;
    this.yearFrom.set(isSelected ? '' : value);
    this.yearTo.set(isSelected ? '' : value);
    this.loadDashboard();
  }

  filterByTaxonomy(orderName: string, sourceGroup: SourceGroupFilter): void {
    const rank = this.rank();
    const field = rank === 'class' ? 'className' : rank;
    const isSelected = this.filters[field] === orderName && this.sourceGroup() === sourceGroup;
    this.filters[field] = isSelected ? '' : orderName;
    this.sourceGroup.set(isSelected ? 'all' : sourceGroup);
    this.loadDashboard();
  }

  selectIucnCategory(category: string): void {
    this.selectedIucnCategory.set(this.selectedIucnCategory() === category ? 'all' : category);
  }

  basisLabel(value: string) {
    const labels: Record<string, string> = {
      HUMAN_OBSERVATION: 'Quan sát trực tiếp',
      PRESERVED_SPECIMEN: 'Mẫu vật lưu trữ',
      MACHINE_OBSERVATION: 'Quan sát bằng thiết bị',
      MATERIAL_SAMPLE: 'Mẫu vật liệu',
      LIVING_SPECIMEN: 'Mẫu vật sống',
      OBSERVATION: 'Quan sát',
      OCCURRENCE: 'Ghi nhận',
      FOSSIL_SPECIMEN: 'Mẫu hóa thạch',
      MATERIAL_CITATION: 'Trích dẫn mẫu vật',
      UNKNOWN: 'Chưa rõ',
    };
    return labels[value] ?? value.replaceAll('_', ' ');
  }

  filterByBasisOfRecord(name: string): void {
    this.basisOfRecord.set(name);
    this.loadDashboard();
  }

  filterBySearch(value: string): void {
    this.search.set(value);
    this.loadDashboard();
  }

  filterByRegion(region: string) {
    this.regions.set([region]);
    this.loadDashboard();
  }

  filterByRegionYear(region: string, year: number): void {
    this.regions.set([region]);
    this.yearFrom.set(String(year));
    this.yearTo.set(String(year));
    this.loadDashboard();
  }

  clearReserve() {
    this.reserveId.set('');
    this.loadDashboard();
  }

  filterByReserve(reserve: StatsReserveMetric): void {
    this.reserveId.set(this.reserveId() === reserve.sourceId ? '' : reserve.sourceId);
    this.loadDashboard();
  }

  filterFromDonut(event: MouseEvent, items: DonutMetric[], filter: 'sourceGroup' | 'search'): void {
    const target = event.currentTarget as HTMLElement;
    const rect = target.getBoundingClientRect();
    const x = event.clientX - rect.left - rect.width / 2;
    const y = event.clientY - rect.top - rect.height / 2;
    const radius = Math.min(rect.width, rect.height) / 2;
    const distance = Math.hypot(x, y);

    if (distance < radius * 0.62 || distance > radius) {
      return;
    }

    const total = items.reduce((sum, item) => sum + item.value, 0);
    const angle = (Math.atan2(y, x) * (180 / Math.PI) + 90 + 360) % 360;
    let cursor = 0;
    const selected = items.find((item) => {
      cursor += total ? (item.value / total) * 360 : 0;
      return angle <= cursor;
    });

    if (!selected || selected.isRemainder) {
      return;
    }

    if (filter === 'sourceGroup') {
      this.sourceGroup.set(selected.key as SourceGroupFilter);
    } else {
      this.regions.set([selected.key]);
    }

    this.loadDashboard();
  }

  exportDashboardCsv(): void {
    const dashboard = this.dashboard();

    if (!dashboard || !this.isBrowser) {
      return;
    }

    const rows: string[][] = [
      ['section', 'name', 'value', 'extra'],
      ['summary', 'totalSpecies', String(dashboard.summary.totalSpecies), ''],
      ['summary', 'totalOccurrences', String(dashboard.summary.totalOccurrences), ''],
      ['summary', 'totalRegions', String(dashboard.summary.totalRegions), ''],
      ['summary', 'imageCount', String(dashboard.summary.imageCount), ''],
      ...dashboard.comparison?.species.flatMap(item => item.cells.map((cell, index) => [
        'species_region', this.comparisonName(item) + ' / ' + dashboard.comparison!.regions[index].region,
        String(cell.count), this.formatEstimate(cell),
      ])) ?? [],
      ...dashboard.speciesGroups.map((item) => [
        'species_group',
        item.label,
        String(item.speciesCount),
        `${item.occurrenceCount} occurrence`,
      ]),
      ...dashboard.occurrencesByYear.map((item) => [
        'year',
        String(item.year),
        String(item.occurrenceCount),
        `${item.speciesCount} species`,
      ]),
      ...dashboard.occurrencesByRegion.map((item) => [
        'region',
        item.region,
        String(item.occurrenceCount),
        `${item.speciesCount} species`,
      ]),
      ...dashboard.taxonomyHighlights.map((item) => [
        `taxonomy_${item.rank}`,
        item.canonicalName,
        String(item.occurrenceCount),
        `${item.speciesCount} species / ${item.regionCount} regions`,
      ]),
      ...dashboard.basisOfRecord.map((item) => ['basis_of_record', item.name, String(item.count), '']),
      ...dashboard.speciesRanking.map((item) => [
        'species_ranking',
        item.vietnameseName || item.scientificName || 'Chưa rõ tên loài',
        String(item.occurrenceCount),
        item.family || '',
      ]),
      ...dashboard.reserveBreakdown.map((item) => [
        'nature_reserve',
        item.name,
        String(item.speciesCount),
        `${item.occurrenceCount} occurrence`,
      ]),
      ...dashboard.iucnSpecies.map((item) => [
        'iucn_species',
        item.vietnameseName || item.scientificName || 'Chưa rõ tên loài',
        item.category,
        item.criteria || '',
      ]),
    ];
    const csv = rows.map((row) => row.map((cell) => `"${String(cell).replace(/^[=+@\-\t\r]/, "'String(cell).replaceAll").replaceAll('"', '""')}"`).join(',')).join('\r\n');
    const blob = new Blob([`\ufeff${csv}`], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');

    anchor.href = url;
    anchor.download = `vn-biodiversity-statistics-${new Date().toISOString().slice(0, 10)}.csv`;
    anchor.click();
    URL.revokeObjectURL(url);
  }

  barWidth(value: number, max: number): string {
    return `${Math.max(3, Math.round((value / Math.max(1, max)) * 100))}%`;
  }


  taxonomyHeatColor(speciesCount: number): string {
    const ratio = speciesCount / this.maxTaxonomySpecies();
    const alpha = 0.12 + ratio * 0.78;
    return `rgba(19, 128, 75, ${alpha.toFixed(2)})`;
  }

  taxonomyHeatTextColor(speciesCount: number): string {
    return speciesCount / this.maxTaxonomySpecies() >= 0.52 ? '#fff' : '#173b2a';
  }

  iucnColor(category: string): string {
    const colors: Record<string, string> = {
      EX: '#111111',
      EW: '#4b215f',
      CR: '#b4142b',
      EN: '#e45d24',
      VU: '#e6a51d',
      NT: '#7e9f35',
      LC: '#2d8b57',
      DD: '#7b8580',
    };

    return colors[category] ?? colors['DD'];
  }

  iucnCategoryCount(category: StatsIucnCategoryMetric): string {
    return `${category.speciesCount.toLocaleString('vi-VN')} loài`;
  }

  private filterIucnItems<T extends StatsIucnSpeciesMetric | StatsIucnGenusMetric>(items: T[]): T[] {
    const category = this.selectedIucnCategory();
    return category === 'all' ? items : items.filter((item) => item.category === category);
  }

  groupRatio(group: StatsGroupMetric, total: number): number {
    return total ? Math.round((group.speciesCount / total) * 100) : 0;
  }

  yearHeight(year: StatsYearMetric): string {
    return `${Math.max(6, Math.round((year.occurrenceCount / this.maxYearOccurrence()) * 100))}%`;
  }

  regionYearHeight(year: StatsRegionYearMetric): string {
    return `${Math.max(6, Math.round((year.occurrenceCount / this.maxRegionYearOccurrence()) * 100))}%`;
  }

  groupColor(key: string): string {
    if (key === 'plant') {
      return '#78b86f';
    }

    if (key === 'insect') {
      return '#d69a36';
    }

    if (key === 'fungi') {
      return '#b85f9b';
    }

    if (key === 'protista') {
      return '#2f90a8';
    }

    return '#1f7a4e';
  }

  regionGroupShare(group: StatsRegionGroupMetric, regionTotal: number): string {
    return this.barWidth(group.occurrenceCount, regionTotal);
  }

  speciesShareWidth(species: StatsSpeciesShareMetric): string {
    return `${Math.max(4, Math.round(species.sharePercent))}%`;
  }

  regionRatio(region: StatsRegionMetric): number {
    const total = this.dashboard()?.summary.totalOccurrences ?? 0;
    return this.roundPercent(region.occurrenceCount, total);
  }

  speciesRankingRatio(species: StatsSpeciesRanking): number {
    const total = this.dashboard()?.summary.totalOccurrences ?? 0;
    return this.roundPercent(species.occurrenceCount, total);
  }

  speciesRankingWidth(species: StatsSpeciesRanking): string {
    return `${Math.max(4, this.speciesRankingRatio(species))}%`;
  }

  regionSpeciesShareItems(regionKey: string): DonutMetric[] {
    const speciesGroup = this.regionSpeciesComposition().find((group) => group.key === regionKey);

    if (!speciesGroup) {
      return [];
    }

    const visibleItems = speciesGroup.items.slice(0, 5).map((species, index) => ({
      key: `${species.sourceTable}-${species.speciesId}`,
      label: species.vietnameseName || species.scientificName || 'Chưa rõ tên',
      value: species.occurrenceCount,
      percent: species.sharePercent,
      color: this.metricColor(index),
      detailUrl: species.detailUrl,
    }));

    return this.withRemainderMetric(visibleItems, speciesGroup.totalOccurrence, 'Loài còn lại');
  }

  regionSpeciesDonutItems(regionKey: string): DonutMetric[] {
    return this.regionSpeciesShareItems(regionKey);
  }

  metricWidth(item: DonutMetric): string {
    return `${Math.max(4, Math.round(item.percent))}%`;
  }

  observedRange(dashboard: StatsDashboard): string {
    const from = dashboard.summary.earliestObservedYear ?? 'Chưa rõ';
    const to = dashboard.summary.latestObservedYear ?? 'Chưa rõ';
    return `${from} - ${to}`;
  }

  metricColor(index: number): string {
    return chartMetricColor(index);
  }

  donutMetricBackground(items: DonutMetric[], normalizeByValue = false): string {
    return buildDonutMetricBackground(items, normalizeByValue);
  }

  speciesGroupDonutItems(groups: StatsGroupMetric[]): DonutMetric[] {
    const total = Math.max(1, groups.reduce((sum, group) => sum + group.speciesCount, 0));

    return groups.map((group) => ({
      key: group.key,
      label: group.label,
      value: group.speciesCount,
      percent: this.roundPercent(group.speciesCount, total),
      color: this.groupColor(group.key),
    }));
  }

  visibleDonutCount(items: DonutMetric[]): number {
    return items.filter((item) => !item.isRemainder).length;
  }

  private buildSpeciesShareGroups(rows: StatsSpeciesShareMetric[], mode: 'sourceGroup' | 'region') {
    const groupMap = new Map<
      string,
      {
        key: string;
        label: string;
        totalOccurrence: number;
        items: StatsSpeciesShareMetric[];
      }
    >();

    for (const row of rows) {
      const key = mode === 'sourceGroup' ? row.sourceGroup : row.region ?? 'Chưa rõ vùng';
      const label = mode === 'sourceGroup' ? row.sourceGroupLabel : row.region ?? 'Chưa rõ vùng';
      const current =
        groupMap.get(key) ??
        {
          key,
          label,
          totalOccurrence: row.totalOccurrence,
          items: [],
        };

      current.totalOccurrence = Math.max(current.totalOccurrence, row.totalOccurrence);
      current.items.push(row);
      groupMap.set(key, current);
    }

    return Array.from(groupMap.values()).sort((left, right) => right.totalOccurrence - left.totalOccurrence);
  }

  private buildRegionBreakdown(rows: StatsRegionGroupMetric[]) {
    const regionMap = new Map<
      string,
      { region: string; totalOccurrence: number; totalSpecies: number; groups: StatsRegionGroupMetric[] }
    >();

    for (const row of rows) {
      const current =
        regionMap.get(row.region) ??
        {
          region: row.region,
          totalOccurrence: 0,
          totalSpecies: 0,
          groups: [],
        };

      current.totalOccurrence += row.occurrenceCount;
      current.totalSpecies += row.speciesCount;
      current.groups.push(row);
      regionMap.set(row.region, current);
    }

    return Array.from(regionMap.values()).sort((left, right) => right.totalOccurrence - left.totalOccurrence);
  }

  private buildRegionYearGroups(rows: StatsRegionYearMetric[]): RegionYearGroup[] {
    const regionMap = new Map<string, RegionYearGroup>();

    for (const row of rows) {
      const current =
        regionMap.get(row.region) ??
        {
          region: row.region,
          totalOccurrence: 0,
          totalSpecies: 0,
          years: [],
        };

      current.totalOccurrence += row.occurrenceCount;
      current.totalSpecies = Math.max(current.totalSpecies, row.speciesCount);
      current.years.push(row);
      regionMap.set(row.region, current);
    }

    return Array.from(regionMap.values()).sort((left, right) => right.totalOccurrence - left.totalOccurrence);
  }

  private buildSpeciesDonut(rows: StatsSpeciesRanking[]): DonutMetric[] {
    const total = Math.max(1, this.dashboard()?.summary.totalOccurrences ?? 1);

    const visibleItems = rows.slice(0, 12).map((species, index) => ({
      key: `${species.sourceTable}-${species.speciesId}`,
      label: species.vietnameseName || species.scientificName || 'Chưa rõ tên',
      value: species.occurrenceCount,
      percent: this.roundPercent(species.occurrenceCount, total),
      color: this.metricColor(index),
      detailUrl: species.detailUrl,
    }));

    return this.withRemainderMetric(visibleItems, total, 'Loài còn lại');
  }

  private buildRegionDonut(rows: StatsRegionMetric[]): DonutMetric[] {
    const total = Math.max(1, this.dashboard()?.summary.totalOccurrences ?? 0);

    const visibleItems = rows.filter(row => row.region !== 'Chưa rõ tỉnh').slice(0, 8).map((region, index) => ({
      key: region.region,
      label: region.region,
      value: region.occurrenceCount,
      percent: this.roundPercent(region.occurrenceCount, total),
      color: this.metricColor(index),
    }));

    return this.withRemainderMetric(visibleItems, total, 'Ghi nhận còn lại');
  }

  private withRemainderMetric(items: DonutMetric[], total: number, label: string): DonutMetric[] {
    return appendRemainderMetric(items, total, label);
  }

  private roundPercent(value: number, total: number): number {
    return calculatePercent(value, total);
  }

  private resolveGroupLabel(group: SourceGroupFilter): string {
    if (group === 'animal') {
      return 'Động vật';
    }

    if (group === 'plant') {
      return 'Thực vật';
    }

    if (group === 'insect') {
      return 'Côn trùng';
    }

    if (group === 'fungi') {
      return 'Nấm';
    }

    if (group === 'protista') {
      return 'Sinh vật nguyên sinh';
    }

    return 'Toàn bộ nhóm sinh vật';
  }

  donutBackground(groups: StatsGroupMetric[]): string {
    const total = groups.reduce((sum, group) => sum + group.speciesCount, 0);

    if (!total) {
      return 'conic-gradient(#dcebe1 0deg 360deg)';
    }

    let cursor = 0;
    const segments = groups.map((group) => {
      const start = cursor;
      cursor += (group.speciesCount / total) * 360;
      return `${this.groupColor(group.key)} ${start}deg ${cursor}deg`;
    });

    return `conic-gradient(${segments.join(', ')})`;
  }
}
