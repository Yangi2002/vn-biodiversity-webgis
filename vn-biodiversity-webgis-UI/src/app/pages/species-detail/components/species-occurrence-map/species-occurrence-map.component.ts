import type { Subscription } from 'rxjs';
import { DecimalPipe, isPlatformBrowser } from '@angular/common';
import {
  AfterViewInit,
  Component,
  DestroyRef,
  ElementRef,
  OnChanges,
  OnDestroy,
  PLATFORM_ID,
  SimpleChanges,
  ViewChild,
  computed,
  inject,
  input,
  output,
  signal,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import type * as Leaflet from 'leaflet';

import type {
  AssistantMapChoice,
  EnvironmentalMap,
  EnvironmentalRegionMeasurement,
  SpeciesOccurrenceMap,
  SpeciesOccurrencePoint,
} from '../../../../data-access/models/occurrence.model';

import { OccurrenceService } from '../../../../data-access/services/occurrence.service';

const VIETNAM_CENTER: Leaflet.LatLngExpression = [16.1, 106.6];
const DEFAULT_ZOOM = 5.8;

const VIETNAM_FOCUS_BOUNDS: Leaflet.LatLngBoundsExpression = [
  [7.8, 101.4],
  [23.9, 110.2],
];

const MAP_INTERACTION_BOUNDS: Leaflet.LatLngBoundsExpression = [
  [5.0, 100.0],
  [24.8, 112.5],
];

const PIN_MARKER_HTML = '<span class="pin-marker-core"></span>';
const DEFAULT_POINT_LIMIT = 700;

const NDVI_COLORS = [
  '#8c4e2b',
  '#d8a455',
  '#e5ecad',
  '#82ae54',
  '#236442',
];

const TEMPERATURE_COLORS = [
  '#2166ac',
  '#91bfdb',
  '#fff1ba',
  '#ed8456',
  '#a51d32',
];

const HUMIDITY_COLORS = [
  '#f4dec1',
  '#b8ded7',
  '#77bfcb',
  '#438cb4',
  '#215078',
];

interface OccurrenceCluster {
  latitude: number;
  longitude: number;
  count: number;
  points: SpeciesOccurrencePoint[];
}

@Component({
  selector: 'app-species-occurrence-map',
  imports: [DecimalPipe],
  templateUrl: './species-occurrence-map.component.html',
  styleUrl: './species-occurrence-map.component.css',
})
export class SpeciesOccurrenceMapComponent
  implements AfterViewInit, OnChanges, OnDestroy
{
  readonly sourceTable = input.required<string>();
  readonly speciesId = input.required<string>();
  readonly speciesName = input('');
  readonly scientificName = input<string | null>(null);
  readonly isEndangeredSpecies = input(false);
  readonly assistantMode = input(false);
  readonly environmentalMap = input<EnvironmentalMap | null>(null);

  readonly assistantSelection = output<AssistantMapChoice | null>();

  private readonly environmentalSelection = signal('');

  protected readonly environmentalLayers = computed(() => {
    const layers = new Map<
      string,
      {
        key: string;
        title: string;
        features: EnvironmentalMap['features'];
      }
    >();

    for (const feature of this.environmentalMap()?.features ?? []) {
      const metric = feature.properties;

      const key = JSON.stringify([
        metric.variable,
        metric.period_start,
        metric.period_end,
        metric.source_name,
        metric.unit,
      ]);

      if (!layers.has(key)) {
        layers.set(key, {
          key,
          title: `${metric.label} · ${metric.period_start} đến trước ${metric.period_end} · ${metric.source_name}`,
          features: [],
        });
      }

      layers.get(key)!.features.push(feature);
    }

    return [...layers.values()];
  });

  protected readonly activeEnvironmentalLayer = computed(() => {
    const layers = this.environmentalLayers();

    const layer =
      layers.find(
        (entry) => entry.key === this.environmentalSelection(),
      ) ?? layers[0];

    if (!layer) return null;

    const { variable, unit } = layer.features[0].properties;

    const values = layer.features.map(
      (feature) => feature.properties.value,
    );

    return {
      ...layer,
      unit,
      min: Math.min(...values),
      max: Math.max(...values),
      colors:
        variable === 'ndvi'
          ? NDVI_COLORS
          : unit === '°C'
            ? TEMPERATURE_COLORS
            : HUMIDITY_COLORS,
    };
  });

  protected selectEnvironmentalLayer(key: string): void {
    this.environmentalSelection.set(key);
    this.renderEnvironmentalLayer();
  }

  protected environmentalRelation(
    metric: EnvironmentalRegionMeasurement,
  ): string {
    if (metric.match_type === 'nearby') {
      return `Vùng đo lân cận · cách điểm ghi nhận khoảng ${metric.distance_m} m`;
    }

    if (metric.match_type === 'area_intersection') {
      return 'Vùng đo giao với vùng khoanh';
    }

    if (
      metric.match_type === 'selected_region' ||
      metric.match_type === 'place_region'
    ) {
      return 'Vùng đo theo phạm vi đã chọn';
    }

    return metric.availability === 'available_point_sample'
      ? 'Số đo tại điểm lấy mẫu GEE'
      : 'Vùng đo chứa điểm ghi nhận';
  }

  protected readonly drawingArea = signal(false);
  protected readonly selectionMessage = signal('');

  private firstCorner?: Leaflet.LatLng;
  private selectionRectangle?: Leaflet.Rectangle;

  protected startArea(): void {
    this.clearAssistantSelection();
    this.drawingArea.set(true);
    this.selectionMessage.set(
      'Chọn hai góc đối diện trên bản đồ.',
    );
  }

  protected clearAssistantSelection(): void {
    this.selectionRectangle?.remove();
    this.selectionRectangle = undefined;
    this.firstCorner = undefined;

    this.drawingArea.set(false);
    this.selectionMessage.set('');

    this.assistantSelection.emit(null);
  }

  private pickCorner(point: Leaflet.LatLng): void {
    if (!this.firstCorner) {
      this.firstCorner = point;
      this.selectionMessage.set('Chọn góc đối diện.');
      return;
    }

    if (!this.leaflet || !this.map) return;

    const bounds = this.leaflet.latLngBounds(
      this.firstCorner,
      point,
    );

    const south = bounds.getSouth();
    const north = bounds.getNorth();
    const west = bounds.getWest();
    const east = bounds.getEast();

    this.firstCorner = undefined;

    if (
      north - south < 0.00001 ||
      east - west < 0.00001 ||
      north - south > 5 ||
      east - west > 5
    ) {
      this.selectionMessage.set(
        'Chọn lại hai góc khác nhau, cách nhau tối đa 5 độ mỗi chiều.',
      );
      return;
    }

    this.selectionRectangle?.remove();

    this.selectionRectangle = this.leaflet
      .rectangle(bounds, {
        color: '#167451',
        interactive: false,
      })
      .addTo(this.map);

    this.drawingArea.set(false);
    this.selectionMessage.set('Đã khoanh vùng để hỏi.');

    this.assistantSelection.emit({
      selection: {
        kind: 'area',
        south,
        north,
        west,
        east,
      },
      label: 'Vùng khoanh trên bản đồ',
    });
  }

  @ViewChild('mapContainer')
  private set mapContainerRef(
    value: ElementRef<HTMLElement> | undefined,
  ) {
    this.mapElement = value;

    if (this.isBrowser && value) {
      void this.initializeMap();
      this.renderPoints();
    }
  }

  protected readonly occurrenceMap =
    signal<SpeciesOccurrenceMap | null>(null);

  protected readonly isLoading = signal(true);
  protected readonly errorMessage = signal('');

  protected readonly selectedPoint =
    signal<SpeciesOccurrencePoint | null>(null);

  protected readonly isMapOverlayVisible = signal(true);
  protected readonly isInsightPanelExpanded = signal(true);
  protected readonly isDetailPanelExpanded = signal(true);

  protected readonly brokenImageKeys =
    signal<Set<string>>(new Set());

  protected readonly yearFromFilter = signal('');
  protected readonly yearToFilter = signal('');
  protected readonly regionFilter = signal('all');
  protected readonly sourceFilter = signal('all');
  protected readonly imageFilter = signal('all');

  private readonly occurrenceService =
    inject(OccurrenceService);

  private readonly destroyRef = inject(DestroyRef);

  private readonly isBrowser = isPlatformBrowser(
    inject(PLATFORM_ID),
  );

  private leaflet?: typeof Leaflet;
  private map?: Leaflet.Map;
  private markerLayer?: Leaflet.LayerGroup;
  private geeLayer?: Leaflet.GeoJSON<EnvironmentalRegionMeasurement>;

  private mapElement?: ElementRef<HTMLElement>;
  private mapInitialization?: Promise<void>;

  private lastRequestKey = '';
  private occurrenceRequest?: Subscription;
  private destroyed = false;

  ngAfterViewInit(): void {
    if (this.isBrowser) {
      void this.initializeMap();
      this.loadSpeciesOccurrences({ fitBounds: true });
    }
  }

  ngOnChanges(changes: SimpleChanges): void {
    if (changes['sourceTable'] || changes['speciesId']) {
      this.lastRequestKey = '';
      this.loadSpeciesOccurrences({ fitBounds: true });
    }

    if (changes['environmentalMap']) {
      this.renderEnvironmentalLayer();
    }

    if (changes['isEndangeredSpecies']) {
      this.renderPoints();
    }
  }

  ngOnDestroy(): void {
    this.destroyed = true;
    this.destroyMap();
  }

  protected yearRange(): string {
    const summary = this.occurrenceMap()?.summary;

    if (
      !summary?.earliestObservedYear ||
      !summary.latestObservedYear
    ) {
      return 'Chưa có dữ liệu';
    }

    return `${summary.earliestObservedYear}-${summary.latestObservedYear}`;
  }

  protected toggleInsightPanel(): void {
    this.isInsightPanelExpanded.update(
      (isExpanded) => !isExpanded,
    );
  }

  protected toggleDetailPanel(): void {
    this.isDetailPanelExpanded.update(
      (isExpanded) => !isExpanded,
    );
  }

  protected toggleMapOverlay(): void {
    this.isMapOverlayVisible.update(
      (isVisible) => !isVisible,
    );
  }

  protected resetSelectedPoint(): void {
    this.selectedPoint.set(null);
    this.focusCurrentOccurrenceBounds();
  }

  protected resetFilters(): void {
    this.yearFromFilter.set('');
    this.yearToFilter.set('');
    this.regionFilter.set('all');
    this.sourceFilter.set('all');
    this.imageFilter.set('all');
    this.selectedPoint.set(null);

    this.loadSpeciesOccurrences({
      fitBounds: true,
      force: true,
    });
  }

  protected updateYearFromFilter(value: string): void {
    this.yearFromFilter.set(value.trim());
  }

  protected updateYearToFilter(value: string): void {
    this.yearToFilter.set(value.trim());
  }

  protected updateRegionFilter(value: string): void {
    this.regionFilter.set(value);
  }

  protected updateSourceFilter(value: string): void {
    this.sourceFilter.set(value);
  }

  protected updateImageFilter(value: string): void {
    this.imageFilter.set(value);
  }

  protected applyMapFilters(): void {
    this.selectedPoint.set(null);

    this.loadSpeciesOccurrences({
      fitBounds: true,
      force: true,
    });
  }

  protected latitudeText(
    point: SpeciesOccurrencePoint,
  ): string {
    return this.displayLatitude(point).toFixed(
      this.isCoordinateProtected() ? 2 : 6,
    );
  }

  protected longitudeText(
    point: SpeciesOccurrencePoint,
  ): string {
    return this.displayLongitude(point).toFixed(
      this.isCoordinateProtected() ? 2 : 6,
    );
  }

  protected canShowOccurrenceImage(
    point: SpeciesOccurrencePoint,
  ): boolean {
    return Boolean(
      point.imageUrl &&
        !this.brokenImageKeys().has(point.occurrenceKey),
    );
  }

  protected markOccurrenceImageBroken(
    point: SpeciesOccurrencePoint,
  ): void {
    this.brokenImageKeys.update(
      (keys) => new Set(keys).add(point.occurrenceKey),
    );
  }

  protected displayedPointCount(): number {
    return this.occurrenceMap()?.points.length ?? 0;
  }

  protected isSamplingMarkers(): boolean {
    const summaryCount =
      this.occurrenceMap()?.summary.totalOccurrences ?? 0;

    return summaryCount > this.displayedPointCount();
  }

  protected sourceOptions(): string[] {
    return this.occurrenceMap()?.filters.basisOfRecord ?? [];
  }

  protected regionOptions(): string[] {
    return this.occurrenceMap()?.filters.regions ?? [];
  }

  protected coordinatesNotice(): string {
    return this.isCoordinateProtected()
      ? 'Loài đang ở mức EN, tọa độ được làm mờ để hạn chế lộ vị trí nhạy cảm.'
      : 'Tọa độ đang hiển thị theo dữ liệu gốc.';
  }

  protected isCoordinateProtected(): boolean {
    return this.isEndangeredSpecies();
  }

  protected placeText(
    point: SpeciesOccurrencePoint,
  ): string {
    return (
      point.gadm ||
      point.locality ||
      point.location ||
      'Chưa rõ vùng ghi nhận'
    );
  }

  protected regionText(
    point: SpeciesOccurrencePoint,
  ): string {
    return (
      point.region ||
      point.gadm ||
      point.location ||
      'Chưa rõ region'
    );
  }

  protected gadmLevelLabel(level: string): string {
    const labels: Record<string, string> = {
      level0: 'Quốc gia',
      level1: 'Tỉnh / thành',
      level2: 'Quận / huyện',
      level3: 'Xã / phường',
    };

    return labels[level] ?? level;
  }

  protected gadmLevelNumber(level: string): string {
    return level.replace('level', 'Level ');
  }

  private loadSpeciesOccurrences(
    options: {
      fitBounds?: boolean;
      force?: boolean;
    } = {},
  ): void {
    if (!this.sourceTable() || !this.speciesId()) {
      this.isLoading.set(false);
      return;
    }

    const requestKey = JSON.stringify({
      basisOfRecord: this.sourceFilter(),
      imageMode: this.imageFilter(),
      region: this.regionFilter(),
      sourceTable: this.sourceTable(),
      speciesId: this.speciesId(),
      yearFrom: this.yearFromFilter(),
      yearTo: this.yearToFilter(),
    });

    if (
      !options.force &&
      requestKey === this.lastRequestKey
    ) {
      return;
    }

    this.occurrenceRequest?.unsubscribe();

    this.lastRequestKey = requestKey;
    this.isLoading.set(true);
    this.errorMessage.set('');

    this.occurrenceRequest = this.occurrenceService
      .getSpeciesOccurrences(
        this.sourceTable(),
        this.speciesId(),
        {
          basisOfRecord: this.sourceFilter(),
          imageMode: this.imageFilter(),
          limit: DEFAULT_POINT_LIMIT,
          region: this.regionFilter(),
          yearFrom: this.yearFromFilter(),
          yearTo: this.yearToFilter(),
        },
      )
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (occurrenceMap) => {
          this.occurrenceMap.set(occurrenceMap);
          this.selectedPoint.set(null);
          this.brokenImageKeys.set(new Set());
          this.isLoading.set(false);

          this.renderPoints({
            fitBounds: options.fitBounds,
          });
        },

        error: () => {
          this.lastRequestKey = '';
          this.occurrenceMap.set(null);
          this.selectedPoint.set(null);

          this.errorMessage.set(
            'Chưa tải được bản đồ phân bố của loài.',
          );

          this.isLoading.set(false);
          this.renderPoints();
        },
      });
  }

  private async initializeMap(): Promise<void> {
    if (
      !this.isBrowser ||
      this.map ||
      this.destroyed
    ) {
      return;
    }

    if (this.mapInitialization) {
      await this.mapInitialization;
      return;
    }

    this.mapInitialization = this.createMap();

    try {
      await this.mapInitialization;
    } catch (error) {
      console.error(
        'Không thể khởi tạo bản đồ Leaflet:',
        error,
      );

      this.errorMessage.set(
        'Không thể khởi tạo bản đồ.',
      );
    } finally {
      this.mapInitialization = undefined;
    }
  }

  private async createMap(): Promise<void> {
    const element = this.mapElement?.nativeElement;

    if (!element || this.destroyed) {
      return;
    }

    // FIX: Sử dụng biến local có kiểu xác định.
    // Tránh lỗi TS2532: Object is possibly undefined.

    const leaflet = this.resolveLeafletModule(
      await import('leaflet'),
    );

    if (
      this.destroyed ||
      this.map ||
      this.mapElement?.nativeElement !== element
    ) {
      return;
    }

    this.leaflet = leaflet;

    this.clearLeafletContainerId(element);

    const map = leaflet
      .map(element, {
        maxBounds: MAP_INTERACTION_BOUNDS,
        maxBoundsViscosity: 1,
        minZoom: 5.7,
        maxZoom: 18,
        preferCanvas: true,
        scrollWheelZoom: true,
        worldCopyJump: false,
        zoomControl: true,
        zoomDelta: 0.5,
        zoomSnap: 0.25,
      })
      .setView(VIETNAM_CENTER, DEFAULT_ZOOM);

    this.map = map;

    const lightCanvasLayer = leaflet.tileLayer(
      'https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}',
      {
        attribution: 'Tiles &copy; Esri',
        maxNativeZoom: 16,
        maxZoom: 18,
        minZoom: 5,
        noWrap: true,
      },
    );

    lightCanvasLayer.addTo(map);

    this.markerLayer = leaflet.layerGroup().addTo(map);

    map.setMaxBounds(MAP_INTERACTION_BOUNDS);

    map.on('click', (event: Leaflet.LeafletMouseEvent) => {
      if (this.drawingArea()) {
        this.pickCorner(event.latlng);
      } else {
        this.selectedPoint.set(null);
      }
    });

    map.on('zoomend', () => {
      this.renderPoints();
    });

    this.renderEnvironmentalLayer();

    this.renderPoints({
      fitBounds: true,
    });

    window.setTimeout(() => {
      if (this.map === map && !this.destroyed) {
        map.invalidateSize();
      }
    }, 120);
  }

  private renderEnvironmentalLayer(): void {
    const map = this.map;
    const leaflet = this.leaflet;

    if (!map || !leaflet) return;

    this.geeLayer?.remove();
    this.geeLayer = undefined;

    const layer = this.activeEnvironmentalLayer();

    if (!layer) return;

    const collection: EnvironmentalMap = {
      type: 'FeatureCollection',
      features: layer.features,
    };

    const geeLayer =
      leaflet.geoJSON<EnvironmentalRegionMeasurement>(
        collection,
        {
          style: (feature) => {
            const metric = feature!.properties;

            const position =
              layer.max === layer.min
                ? 0.5
                : (metric.value - layer.min) /
                  (layer.max - layer.min);

            const colorIndex = Math.max(
              0,
              Math.min(
                layer.colors.length - 1,
                Math.floor(
                  position * layer.colors.length,
                ),
              ),
            );

            const color = layer.colors[colorIndex];

            return {
              color,
              weight: 2,
              fillColor: color,
              fillOpacity: 0.5,
              dashArray:
                metric.match_type === 'nearby'
                  ? '6 4'
                  : undefined,
            };
          },

          onEachFeature: (feature, shape) => {
            const metric = feature.properties;

            const popup =
              document.createElement('div');

            const lines = [
              metric.region_label,

              `${metric.label}: ${metric.value} ${metric.unit}`.trim(),

              `${metric.period_start} đến trước ${metric.period_end} · ${metric.source_name}`,

              this.environmentalRelation(metric),

              ...(metric.display_generalized
                ? ['Ô hiển thị đã làm tròn']
                : []),
            ];

            for (const line of lines) {
              const row =
                document.createElement('div');

              row.textContent = line;
              popup.append(row);
            }

            shape.bindPopup(popup);
          },
        },
      ).addTo(map);

    this.geeLayer = geeLayer;

    const bounds = geeLayer.getBounds();

    if (bounds.isValid()) {
      map.fitBounds(bounds.pad(0.18), {
        maxZoom: 13,
      });
    }
  }

  private renderPoints(
    options: { fitBounds?: boolean } = {},
  ): void {
    const map = this.map;
    const leaflet = this.leaflet;
    const markerLayer = this.markerLayer;

    if (!map || !leaflet || !markerLayer) {
      return;
    }

    markerLayer.clearLayers();

    const points = this.occurrenceMap()?.points ?? [];

    if (!points.length) {
      if (!this.geeLayer) {
        this.focusVietnam();
      }

      return;
    }

    const bounds = leaflet.latLngBounds([]);

    for (const point of points) {
      bounds.extend([
        this.displayLatitude(point),
        this.displayLongitude(point),
      ]);
    }

    for (const cluster of this.clusterPoints(points)) {
      if (cluster.count === 1) {
        this.addOccurrenceMarker(cluster.points[0]);
      } else {
        this.addClusterMarker(cluster);
      }
    }

    if (
      options.fitBounds &&
      !this.geeLayer &&
      bounds.isValid()
    ) {
      this.focusOccurrenceBounds(bounds);
    }
  }

  private addOccurrenceMarker(
    point: SpeciesOccurrencePoint,
  ): void {
    const leaflet = this.leaflet;
    const markerLayer = this.markerLayer;

    if (!leaflet || !markerLayer) return;

    const marker = this.createOccurrenceMarker(point);

    marker.bindPopup(this.buildPopup(point), {
      autoPan: false,
      className: 'species-occurrence-popup',
      maxWidth: 280,
    });

    marker.on(
      'click',
      (event: Leaflet.LeafletMouseEvent) => {
        leaflet.DomEvent.stopPropagation(
          event.originalEvent,
        );

        if (this.drawingArea()) {
          marker.closePopup();
          this.pickCorner(event.latlng);
          return;
        }

        this.selectedPoint.set(point);
        this.isInsightPanelExpanded.set(true);

        if (this.assistantMode()) {
          this.selectionRectangle?.remove();
          this.selectionRectangle = undefined;

          this.selectionMessage.set(
            'Đã chọn điểm ghi nhận để hỏi.',
          );

          this.assistantSelection.emit({
            selection: {
              kind: 'point',
              occurrence_key: point.occurrenceKey,
            },

            label: [
              'Điểm ghi nhận',
              point.region,
              point.observedDate?.slice(0, 10),
            ]
              .filter(Boolean)
              .join(' · '),
          });
        }
      },
    );

    marker.addTo(markerLayer);
  }

  private addClusterMarker(
    cluster: OccurrenceCluster,
  ): void {
    const leaflet = this.leaflet;
    const markerLayer = this.markerLayer;

    if (!leaflet || !markerLayer) return;

    const marker = leaflet.circleMarker(
      [cluster.latitude, cluster.longitude],
      {
        className: 'species-occurrence-cluster',
        color: '#0f6f43',
        fillColor: '#17814d',
        fillOpacity: 0.78,
        radius: Math.min(
          13 + Math.sqrt(cluster.count) * 2,
          34,
        ),
        weight: 2,
      },
    );

    marker.bindTooltip(
      `${cluster.count.toLocaleString('vi-VN')} điểm ghi nhận`,
      {
        className: 'species-cluster-tooltip',
        direction: 'top',
        sticky: true,
      },
    );

    marker.on(
      'click',
      (event: Leaflet.LeafletMouseEvent) => {
        leaflet.DomEvent.stopPropagation(
          event.originalEvent,
        );

        const map = this.map;

        if (!map) return;

        map.setView(
          [cluster.latitude, cluster.longitude],
          Math.min(
            (map.getZoom() || DEFAULT_ZOOM) + 2,
            12,
          ),
          {
            animate: false,
          },
        );
      },
    );

    marker.addTo(markerLayer);
  }

  private clusterPoints(
    points: SpeciesOccurrencePoint[],
  ): OccurrenceCluster[] {
    const zoom = this.map?.getZoom() ?? DEFAULT_ZOOM;

    if (zoom >= 9 || points.length < 80) {
      return points.map((point) => ({
        count: 1,
        latitude: this.displayLatitude(point),
        longitude: this.displayLongitude(point),
        points: [point],
      }));
    }

    const precision = zoom >= 7 ? 1 : 0.5;

    const clusters =
      new Map<string, OccurrenceCluster>();

    for (const point of points) {
      const latitude = this.displayLatitude(point);
      const longitude = this.displayLongitude(point);

      const key =
        `${Math.round(latitude / precision)}:` +
        `${Math.round(longitude / precision)}`;

      const cluster = clusters.get(key);

      if (cluster) {
        cluster.count += 1;

        cluster.latitude +=
          (latitude - cluster.latitude) /
          cluster.count;

        cluster.longitude +=
          (longitude - cluster.longitude) /
          cluster.count;

        cluster.points.push(point);
      } else {
        clusters.set(key, {
          count: 1,
          latitude,
          longitude,
          points: [point],
        });
      }
    }

    return Array.from(clusters.values());
  }

  private createOccurrenceMarker(
    point: SpeciesOccurrencePoint,
  ): Leaflet.Marker {
    const leaflet = this.leaflet;

    if (!leaflet) {
      throw new Error('Leaflet chưa được khởi tạo.');
    }

    const pinIcon = leaflet.divIcon({
      className: this.isCoordinateProtected()
        ? 'species-pin-marker is-protected'
        : 'species-pin-marker',

      html: PIN_MARKER_HTML,
      iconAnchor: [14, 34],
      iconSize: [28, 34],
      popupAnchor: [0, -30],
    });

    return leaflet.marker(
      [
        this.displayLatitude(point),
        this.displayLongitude(point),
      ],
      {
        icon: pinIcon,
        keyboard: true,
        title: this.placeText(point),
      },
    );
  }

  private focusOccurrenceBounds(
    bounds: Leaflet.LatLngBounds,
  ): void {
    if (!this.map || !bounds.isValid()) {
      return;
    }

    this.map.fitBounds(bounds.pad(0.22), {
      animate: false,
      maxZoom: 9,
      paddingBottomRight: [430, 70],
      paddingTopLeft: [380, 36],
    });
  }

  // FIX: Hoàn thiện phương thức bị cắt ngang
  // tại dòng 631-644 của file cũ.

  private focusCurrentOccurrenceBounds(): void {
    const leaflet = this.leaflet;

    if (!leaflet || !this.map) {
      return;
    }

    const points = this.occurrenceMap()?.points ?? [];

    if (!points.length) {
      this.focusVietnam();
      return;
    }

    const bounds = leaflet.latLngBounds([]);

    for (const point of points) {
      bounds.extend([
        this.displayLatitude(point),
        this.displayLongitude(point),
      ]);
    }

    if (bounds.isValid()) {
      this.focusOccurrenceBounds(bounds);
    }
  }

  // FIX: Bổ sung phương thức focusVietnam.

  private focusVietnam(): void {
    this.map?.fitBounds(VIETNAM_FOCUS_BOUNDS, {
      animate: false,
    });
  }

  // FIX: Bổ sung phương thức displayLatitude.

  private displayLatitude(
    point: SpeciesOccurrencePoint,
  ): number {
    const latitude = point.latitude;

    return this.isCoordinateProtected()
      ? Math.round(latitude * 100) / 100
      : latitude;
  }

  // FIX: Bổ sung phương thức displayLongitude.

  private displayLongitude(
    point: SpeciesOccurrencePoint,
  ): number {
    const longitude = point.longitude;

    return this.isCoordinateProtected()
      ? Math.round(longitude * 100) / 100
      : longitude;
  }

  // FIX: Xử lý dynamic import của Leaflet.

  private resolveLeafletModule(
    module: typeof Leaflet,
  ): typeof Leaflet {
    const candidate = module as typeof Leaflet & {
      default?: typeof Leaflet;
    };

    if (typeof candidate.map === 'function') {
      return candidate;
    }

    if (
      candidate.default &&
      typeof candidate.default.map === 'function'
    ) {
      return candidate.default;
    }

    throw new Error(
      'Không thể tải module Leaflet.',
    );
  }

  // FIX: Kiểm tra container Leaflet.
  // Không xóa ID của một map đang hoạt động.

  private clearLeafletContainerId(
    element: HTMLElement,
  ): void {
    const container = element as HTMLElement & {
      _leaflet_id?: number;
    };

    if (container._leaflet_id != null) {
      throw new Error(
        'Leaflet map container is already initialized.',
      );
    }
  }

  // FIX: Bổ sung popup của điểm ghi nhận.

  private buildPopup(
    point: SpeciesOccurrencePoint,
  ): HTMLElement {
    const popup = document.createElement('div');

    const heading = document.createElement('strong');

    heading.textContent =
      this.speciesName() ||
      this.scientificName() ||
      'Điểm ghi nhận';

    popup.append(heading);

    const lines = [
      this.placeText(point),

      `Vĩ độ: ${this.latitudeText(point)}`,

      `Kinh độ: ${this.longitudeText(point)}`,

      ...(point.observedDate
        ? [
            `Ngày ghi nhận: ${point.observedDate.slice(0, 10)}`,
          ]
        : []),
    ];

    for (const line of lines) {
      const row = document.createElement('div');

      row.textContent = line;

      popup.append(row);
    }

    return popup;
  }

  // FIX: Bổ sung phương thức destroyMap.
  // Giải phóng tài nguyên khi component bị hủy.

  private destroyMap(): void {
    this.occurrenceRequest?.unsubscribe();
    this.occurrenceRequest = undefined;

    this.selectionRectangle?.remove();
    this.selectionRectangle = undefined;

    this.firstCorner = undefined;

    this.geeLayer?.remove();
    this.geeLayer = undefined;

    this.markerLayer?.clearLayers();
    this.markerLayer?.remove();
    this.markerLayer = undefined;

    this.map?.off();
    this.map?.remove();

    this.map = undefined;
    this.leaflet = undefined;
    this.mapInitialization = undefined;
  }
}
