import { Component, DestroyRef, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { SiteHeaderComponent } from '../../shared/components/site-header/site-header.component';
import { HttpApiService } from '../../core/api/http-api.service';
import { AdminAuthService } from '../../data-access/services/auth/admin-auth.service';
import { SpeciesOccurrenceMapComponent } from '../species-detail/components/species-occurrence-map/species-occurrence-map.component';
import type { AssistantMapChoice, EnvironmentalMap, EnvironmentalRegionMeasurement } from '../../data-access/models/occurrence.model';
interface Answer {
  answer_origin?: 'native_model' | 'evidence_policy' | 'database_query' | 'evidence_reader';
  requires_entity_resolution?: boolean;
  candidates?: { entity_id: string; names: string[]; scientific_name?: string | null }[];
  context?: { entity_id?: string; map_selection?: AssistantMapChoice['selection'] } | null;
  session_id?: string;
  presentation?: { text_only: boolean; show_map: boolean; show_media: boolean; show_text?: boolean };
  guarded_answer?: string | null;
  raw_answer?: string | null;
  answer_diagnostics?: { lexically_supported?: boolean; provided_source_lexically_supported?: boolean };
  species_profile?: { url: string; table: string; species_id: string; name: string | null;
    scientific_name: string | null; has_occurrences: boolean } | null;
  map_context?: { kind: 'point' | 'area'; observed_date: string | null; period_start: string | null;
    period_end: string | null; period_basis: 'question' | 'conversation' | 'occurrence_month' | 'latest_available' };
  environmental_metrics?: Omit<EnvironmentalRegionMeasurement, 'display_generalized'>[];
  environmental_map?: EnvironmentalMap | null;
  sources?: { number: number; title?: string; content?: string; document_id?: string; source_name?: string; url: string | null; project_url?: string | null }[];
  answer: string;
  model_version: string;
  finish_reason: string;
  citations: { number: number; title: string; url: string | null; project_url?: string | null }[];
  media: { url: string; type: string; source_number: number | null; creator?: string | null; license?: string | null }[];
}
interface Turn {
  question: string;
  mapFocus?: MapFocus | null;
  result?: Answer;
  error?: string;
}
interface MapFocus extends AssistantMapChoice {
  entityId: string;
  speciesName: string;
}
@Component({
  selector: 'app-ai-page',
  imports: [FormsModule, RouterLink, SiteHeaderComponent, SpeciesOccurrenceMapComponent],
  template: `
    <app-site-header sectionLabel="Chế độ AI" />
    <main>
      <header>
        <div>
          <img src="/Header-logo-header.png" width="48" height="48" alt="" />
          <h1>STACBOT-1.0</h1>
          <p>Sinh thái & đa dạng sinh học</p>
        </div>
        <button (click)="clear()" [disabled]="busy() || !turns().length">
          Cuộc trò chuyện mới
        </button>
      </header>
      <section aria-label="Cuộc trò chuyện" aria-live="polite" [attr.aria-busy]="busy()">
        @if (!turns().length) {
          <div class="empty"><h2>Bạn muốn tìm hiểu loài nào?</h2></div>
        }
        @for (turn of turns(); track $index) {
          <article>
            <strong>Bạn</strong>
            <p>{{ turn.question }}</p>
            @if (turn.result; as result) {
              <div class="answer">
                <strong>STACBOT · v{{ result.model_version }}</strong>
                @if (result.presentation?.show_text === false && result.answer) {
                  <p role="status">{{ displayedAnswer(result) }}</p>
                }
                @if (result.presentation?.show_text !== false) {
                <p>{{ displayedAnswer(result) }}</p>
                @if (result.map_context; as context) {
                  @if (context.period_start) {
                    <p><small>Kỳ truy vấn: {{ context.period_start }} đến trước {{ context.period_end }}
                      @if (context.period_basis === 'occurrence_month') { · tháng của điểm ghi nhận }
                    </small></p>
                  }
                }
                @if (result.species_profile; as profile) {
                  <p><a [routerLink]="profile.url">Xem hồ sơ {{ profile.name || profile.scientific_name }} trên WebGIS</a></p>
                }
                @if (result.environmental_metrics?.length) {
                  <div class="environment">
                    @for (metric of result.environmental_metrics; track $index) {
                      <article>
                        <strong>{{ metric.label }}: {{ metric.value }} {{ metric.unit }}</strong>
                        <p>{{ metric.region_label }} · {{ metric.period_start }} đến trước {{ metric.period_end }}</p>
                        @if (metric.match_type === 'nearby') {
                          <p>Tham chiếu lân cận · khoảng {{ metric.distance_m }} m đến ranh vùng đo</p>
                        }
                        @if (safeUrl(metric.source_url); as url) {
                          <a [href]="url" target="_blank" rel="noopener noreferrer">{{ metric.source_name }}</a>
                        } @else { <small>{{ metric.source_name }}</small> }
                      </article>
                    }
                  </div>
                }
                @if (result.sources?.length) {
                  <details><summary>Tài liệu đã truy xuất</summary><ul>
                    @for (source of result.sources; track source.number) {
                      <li><span>[{{ source.number }}] {{ source.title || source.source_name || source.document_id || 'Nguồn dữ liệu' }}</span>
                        @if (source.content) { <p>{{ source.content }}</p> }
                        @if (source.project_url; as projectUrl) { <a [routerLink]="projectUrl">Hồ sơ WebGIS</a> }
                        @if (safeUrl(source.url); as url) { <a [href]="url" target="_blank" rel="noopener noreferrer">Nguồn gốc</a> }
                      </li>
                    }
                  </ul></details>
                }
                @if (result.finish_reason === 'token_limit') {
                  <p>Phản hồi đã chạm giới hạn độ dài.</p>
                }
                @if (result.citations.length) {
                  <h3>Nguồn trích dẫn</h3>
                  <ul>
                    @for (source of result.citations; track source.number) {
                      <li>
                        @if (safeUrl(source.url); as url) {
                          <a [href]="url" target="_blank" rel="noopener noreferrer"
                            >[{{ source.number }}] {{ source.title }}</a
                          >
                        } @else {
                          <span>[{{ source.number }}] {{ source.title }}</span>
                        }
                        @if (source.project_url; as projectUrl) {
                          · <a [routerLink]="projectUrl">Hồ sơ WebGIS</a>
                        }
                      </li>
                    }
                  </ul>
                }
                }
                @if (result.requires_entity_resolution && result.candidates?.length) {
                  <div class="actions" aria-label="Chọn hồ sơ loài">
                    @for (candidate of result.candidates; track candidate.entity_id) {
                      <button type="button" [disabled]="busy()"
                        (click)="send(turn.question, candidate.entity_id)">
                        {{ candidate.scientific_name || candidate.names[0] }}
                      </button>
                    }
                  </div>
                }
                @if (showVisual(turn.question, result, 'show_media') && result.media.length) {
                <div class="media">
                  @for (item of result.media; track $index) {
                    @if (safeUrl(item.url); as url) {
                      <figure>
                        @if (item.type === 'image') {
                          <img
                            [src]="url"
                            [alt]="result.species_profile?.name || 'Ảnh loài'"
                            loading="lazy"
                            referrerpolicy="no-referrer"
                            (error)="hideBrokenImage($event)"
                          />
                        }
                        <figcaption>
                          <a [href]="url" target="_blank" rel="noopener noreferrer"
                            >Xem ảnh</a
                          >
                          @if (item.creator) { · {{ item.creator }} }
                          @if (item.license) { · {{ item.license }} }
                        </figcaption>
                      </figure>
                    }
                  }
                </div>
                }
                @if (showVisual(turn.question, result, 'show_map') && (result.species_profile || result.environmental_map)) {
                    @defer (on viewport) {
                      <app-species-occurrence-map [sourceTable]="result.species_profile?.table || ''"
                        [speciesId]="result.species_profile?.species_id || ''"
                        [speciesName]="result.species_profile?.name || ''" [scientificName]="result.species_profile?.scientific_name || null"
                        [environmentalMap]="result.environmental_map || null"
                        [isEndangeredSpecies]="true" [assistantMode]="!!result.species_profile"
                        (assistantSelection)="chooseMap(result.species_profile, $event)" />
                    } @placeholder {
                      <p>Đang chuẩn bị bản đồ ghi nhận.</p>
                    }
                }
              </div>
            } @else if (turn.error) {
              <div role="alert">
                <p>{{ turn.error }}</p>
                <button (click)="send(turn.question, undefined, turn.mapFocus || null)" [disabled]="busy()">Thử lại</button>
              </div>
            } @else {
              <p role="status">Đang tìm nguồn và tạo phản hồi…</p>
            }
          </article>
        }
      </section>
      <footer>
        @if (auth.isAuthenticated()) {
          <form (ngSubmit)="send()">
            @if (mapFocus(); as focus) {
              <p class="map-focus">
                <span>{{ focus.speciesName }} · {{ focus.label }}</span>
                @if (focus.selection.period; as period) {
                  <small>{{ period.start }} đến trước {{ period.end }}</small>
                }
                <button type="button" (click)="clearMap()">Bỏ ngữ cảnh bản đồ</button>
              </p>
            }
            <label for="question">Câu hỏi</label
            ><textarea
              id="question"
              name="question"
              [(ngModel)]="question"
              maxlength="1000"
              rows="3"
              placeholder="Hỏi về loài, phân bố hoặc bảo tồn…"
              [disabled]="busy()"
            ></textarea>
            <div class="actions">
              <small>{{ question.length }}/1000</small
              ><button type="submit" [disabled]="busy() || !question.trim()">Gửi câu hỏi</button>
            </div>
          </form>
        } @else {
          <p>Đăng nhập để hỏi STACBOT.</p>
          <a routerLink="/login" [queryParams]="{ returnUrl: '/ai' }">Đăng nhập</a>
        }
      </footer>
    </main>
  `,
  styles: `
    :host {
      display: block;
      min-height: 100vh;
      background: #f5f7f6;
      color: #17251f;
    }
    main {
      max-width: 1040px;
      margin: auto;
      padding: 24px;
    }
    header,
    .actions {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      flex-wrap: wrap;
    }
    .map-focus {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 8px;
    }
    header {
      padding-bottom: 22px;
      border-bottom: 1px solid #d9e1dc;
    }
    header img {
      float: left;
      margin-right: 16px;
    }
    h1 {
      font-size: 24px;
      margin: 0;
    }
    h2 {
      font-size: 24px;
    }
    h3 {
      font-size: 14px;
    }
    header p {
      margin: 4px 0;
      color: #53635b;
    }
    button {
      border: 1px solid #19764d;
      border-radius: 6px;
      padding: 10px 16px;
      background: #19764d;
      color: white;
      font: inherit;
      cursor: pointer;
    }
    button:disabled {
      opacity: 0.5;
      cursor: default;
    }
    button:focus-visible,
    a:focus-visible,
    textarea:focus-visible {
      outline: 3px solid #b37c19;
      outline-offset: 3px;
    }
    header button {
      background: transparent;
      color: #19764d;
    }
    section {
      min-height: 300px;
    }
    .empty {
      padding: 70px 16px;
      text-align: center;
    }
    article {
      padding: 24px 0;
      border-bottom: 1px solid #d9e1dc;
    }
    .answer {
      margin-top: 24px;
      border-left: 3px solid #19764d;
      padding-left: 16px;
    }
    p {
      line-height: 1.7;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
    }
    a {
      color: #176c91;
      overflow-wrap: anywhere;
    }
    li {
      margin: 10px 0;
    }
    small {
      color: #617369;
    }
    footer {
      padding: 24px 0;
    }
    label {
      display: block;
      margin-bottom: 8px;
      font-weight: 600;
    }
    textarea {
      width: 100%;
      box-sizing: border-box;
      resize: vertical;
      min-height: 96px;
      max-height: 260px;
      border: 1px solid #adbbb2;
      border-radius: 6px;
      padding: 14px;
      font: inherit;
      background: white;
    }
    .actions {
      margin-top: 10px;
    }
    .media {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 16px;
    }
    .environment {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
      gap: 12px;
    }
    .environment article {
      margin: 0;
      padding: 12px;
    }
    figure {
      margin: 0;
      min-width: 0;
    }
    figure img {
      width: 100%;
      aspect-ratio: 4/3;
      object-fit: contain;
      background: #e9eeeb;
    }
    figcaption {
      font-size: 13px;
      padding: 8px 0;
    }
    @media (max-width: 600px) {
      main {
        padding: 16px;
      }
      h1,
      h2 {
        font-size: 21px;
      }
      .empty {
        padding: 40px 0;
      }
    }
  `,
})
export class AssistantBotPage {
  protected readonly auth = inject(AdminAuthService);
  private readonly api = inject(HttpApiService);
  private readonly destroyRef = inject(DestroyRef);
  protected readonly turns = signal<Turn[]>([]);
  protected readonly busy = signal(false);
  protected readonly mapFocus = signal<MapFocus | null>(null);
  private sessionId: string | null = null;
  private mapChanged = false;
  protected question = '';

  ngOnInit(): void {
    if (!this.auth.isAuthenticated()) return;
    this.busy.set(true);
    this.api.get<{ session_id: string; turns: Turn[] } | null>('assistant-bot/chat/latest')
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (session) => {
          if (session) {
            this.sessionId = session.session_id;
            this.turns.set(session.turns);
            const last = session.turns.at(-1)?.result;
            if (last) this.restoreMap(last);
          }
          this.busy.set(false);
        },
        error: () => this.busy.set(false),
      });
  }
  protected hideBrokenImage(event: Event): void {
    (event.target as HTMLImageElement).hidden = true;
  }
  protected safeUrl(value: string | null): string | null {
    if (value?.startsWith('/api/species/') && !value.includes('\\')) return value;
    try {
      return value && ['http:', 'https:'].includes(new URL(value).protocol) ? value : null;
    } catch {
      return null;
    }
  }
  protected clear(): void {
    if (!this.busy()) {
      this.turns.set([]);
      this.mapFocus.set(null);
      this.sessionId = null;
      this.mapChanged = false;
    }
  }
  protected chooseMap(profile: Answer['species_profile'], choice: AssistantMapChoice | null): void {
    if (!profile) return;
    const entityId = `species:${profile.table}:${profile.species_id}`;
    if (choice) {
      this.mapFocus.set({ ...choice, entityId, speciesName: profile.name || profile.scientific_name || profile.species_id });
      this.mapChanged = true;
    } else if (this.mapFocus()?.entityId === entityId) {
      this.clearMap();
    }
  }
  protected clearMap(): void {
    this.mapFocus.set(null);
    this.mapChanged = true;
  }
  private restoreMap(result: Answer): void {
    const context = result.context;
    if (!context?.entity_id || !context.map_selection) {
      this.mapFocus.set(null);
      return;
    }
    const selection = context.map_selection;
    this.mapFocus.set({ selection, entityId: context.entity_id,
      speciesName: result.species_profile?.name || result.species_profile?.scientific_name || '',
      label: selection.kind === 'point' ? 'Điểm ghi nhận ' + selection.occurrence_key : 'Vùng khoanh',
    });
  }
  protected displayedAnswer(result: Answer): string {
    const diagnostics = result.answer_diagnostics;
    return result.guarded_answer && (
      diagnostics?.lexically_supported === false ||
      diagnostics?.provided_source_lexically_supported === false
    ) ? 'Chưa tạo được câu trả lời có căn cứ từ các nguồn đã tìm thấy. Bạn có thể xem tài liệu truy xuất bên dưới.' : result.answer;
  }
  protected showVisual(question: string, result: Answer, flag: 'show_map' | 'show_media'): boolean {
    if (result.presentation?.[flag] === false) return false;
    // Older saved replies can predate support for the full Vietnamese restriction.
    const hidden = flag === 'show_map' ? /bản\s+đồ|tọa\s+độ|toạ\s+độ/iu : /hình\s+ảnh|(?:^|\s)ảnh\b/iu;
    return !Array.from(question.matchAll(/(?:không\s+cần|không\s+muốn|đừng)\s+([^?!;\.]+)/giu))
      .some(match => hidden.test(match[1]));
  }

  protected send(value = this.question, selectedEntity?: string, focus = selectedEntity ? null : this.mapFocus()): void {
    const question = value.trim();
    if (!question || question.length > 1000 || this.busy() || !this.auth.isAuthenticated()) return;
    this.question = '';
    this.busy.set(true);
    const index = this.turns().length;
    const applyMap = !!focus && (this.mapChanged || focus !== this.mapFocus());
    const entityId = selectedEntity || (applyMap ? focus?.entityId : undefined);
    this.turns.update((items) => [...items, { question, mapFocus: focus }]);
    const update = (patch: Partial<Turn>) =>
      this.turns.update((items) =>
        items.map((item, i) => (i === index ? { ...item, ...patch } : item)),
      );
    this.api
      .post<Answer>('assistant-bot/answer', {
        question, decoding: 'auto', session_id: this.sessionId, ...(entityId ? { entity_id: entityId } : {}),
        ...(applyMap && focus ? { map_selection: focus.selection } : {}),
        ...(!focus && this.mapChanged ? { clear_map: true } : {}),
      })
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (result) => {
          update({ result });
          this.sessionId = result.session_id || this.sessionId;
          if (focus === this.mapFocus() || selectedEntity) {
            this.mapChanged = false;
            this.restoreMap(result);
          }
          this.busy.set(false);
        },
        error: (error) => {
          update({
            error:
              error.status === 401
                ? 'Phiên đăng nhập đã hết hạn.'
                : error.status === 400 && focus
                  ? 'Không thể dùng điểm hoặc vùng với câu hỏi này. Hãy chọn lại, hoặc bỏ ngữ cảnh để hỏi về loài khác.'
                : error.status === 429
                  ? 'Model đang xử lý câu hỏi trước. Vui lòng chờ rồi thử lại.'
                  : error.status === 504
                    ? 'Model đã hết thời gian xử lý. Hãy thử câu hỏi ngắn hơn, không gửi lại liên tục.'
                : 'Chưa nhận được phản hồi. Kiểm tra dịch vụ AI rồi thử lại.',
          });
          this.busy.set(false);
        },
      });
  }
}
