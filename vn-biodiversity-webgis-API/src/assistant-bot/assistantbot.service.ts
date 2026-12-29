import { BadRequestException, GatewayTimeoutException, HttpException, Inject, Injectable, ServiceUnavailableException } from '@nestjs/common';
import { STAC_ENV, STAC_FETCH } from './assistantbot.runtime';
import type { StacEnv, StacFetch } from './assistantbot.runtime';

export interface AssistantBotAnswer {
  answer: string;
  sources: Array<{ number: number; document_id: string; title: string; url: string | null; source_name: string }>;
  citations: AssistantBotAnswer['sources'];
  media: Array<{ url: string; type: 'image' | 'video' | 'audio'; source_number: number | null; license: string | null; creator: string | null }>;
  status: 'generated' | 'insufficient_evidence';
  model_version: string;
  model_id: string;
  request_id: string;
  finish_reason: string;
  citation_numbers_valid: boolean;
  retrieval_profile: string;
  model_kind: 'native_transformer';
  native_checkpoint_sha256: string;
  experimental: true;
  answer_origin: 'native_model' | 'evidence_policy' | 'database_query' | 'evidence_reader';
  evidence_reader_sha256?: string;
  presentation?: AssistantConversationContext['presentation'];
  raw_answer: string | null;
  guarded_answer?: string | null;
  requires_entity_resolution?: boolean;
  candidates?: Array<{ entity_id: string; names: string[]; scientific_name?: string | null; source_table?: string }>;
  context?: AssistantConversationContext | null;
  answer_diagnostics?: { provided_source_lexically_supported?: boolean; lexically_supported?: boolean };
}

export type AssistantMapSelection = (
  | { kind: 'point'; occurrence_key: string }
  | { kind: 'area'; south: number; north: number; west: number; east: number }
) & { period?: { start: string; end: string } };

export interface AssistantBotScope {
  entity_id?: string;
  region_key?: string;
  start?: string;
  end?: string;
  decoding?: 'auto' | 'raw' | 'controlled';
  map_selection?: AssistantMapSelection;
  clear_map?: boolean;
}

export interface AssistantConversationContext {
  entity_id?: string;
  map_selection?: AssistantMapSelection;
  period?: { start: string; end: string };
  place_reference?: string;
  presentation?: { text_only: boolean; show_map: boolean; show_media: boolean; show_text?: boolean };
}

function validMapSelection(value: AssistantMapSelection | undefined): boolean {
  if (!value || typeof value !== 'object') return false;
  if (value.period !== undefined) {
    const date = /^\d{4}-\d{2}-\d{2}$/;
    if (!value.period || typeof value.period.start !== 'string' || typeof value.period.end !== 'string' ||
        !date.test(value.period.start) || !date.test(value.period.end) || value.period.start >= value.period.end) return false;
  }
  if (value.kind === 'point') return typeof value.occurrence_key === 'string' && /^\d{1,24}$/.test(value.occurrence_key);
  if (value.kind !== 'area') return false;
  const { south, north, west, east } = value;
  return [south, north, west, east].every(Number.isFinite) &&
    south >= -90 && north <= 90 && west >= -180 && east <= 180 &&
    north > south && north - south <= 5 && east > west && east - west <= 5;
}

export interface NativeModelHealth {
  status: 'ready';
  model_id: 'stac-bot';
  model_kind: 'native_transformer';
  native_checkpoint_sha256: string;
  evidence_reader_sha256?: string;
  model_version: string;
  experimental: true;
}

@Injectable()
export class AssistantBotService {
  constructor(
    @Inject(STAC_ENV) private readonly env: StacEnv,
    @Inject(STAC_FETCH) private readonly request: StacFetch,
  ) {}

  private configuration() {
    const base = this.env('STAC_SERVICE_URL');
    const key = this.env('STAC_INTERNAL_KEY');
    const checkpoint = this.env('STAC_EXPECTED_CHECKPOINT_SHA256');
    const reader = this.env('STAC_EXPECTED_READER_SHA256') || undefined;
    if (!base || !key || key.length < 32 || !checkpoint || !/^[a-f0-9]{64}$/.test(checkpoint)) {
      throw new ServiceUnavailableException('Native STAC URL, internal key and expected checkpoint must be configured');
    }
    try {
      const url = new URL(base);
      if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
        throw new Error('Invalid service URL');
      }
    } catch {
      throw new ServiceUnavailableException('Invalid STAC service URL');
    }
    if (reader && !/^[a-f0-9]{64}$/.test(reader)) {
      throw new ServiceUnavailableException('Invalid STAC Evidence Reader checksum');
    }
    return { base, key, checkpoint, reader };
  }

  private assertNative(value: unknown, checkpoint: string, reader?: string): asserts value is NativeModelHealth {
    if (!value || typeof value !== 'object') throw new Error('Invalid STAC response');
    const model = value as Record<string, unknown>;
    if (model.model_id !== 'stac-bot' || model.model_kind !== 'native_transformer' ||
        model.native_checkpoint_sha256 !== checkpoint || model.experimental !== true ||
        typeof model.model_version !== 'string' || (reader !== undefined && model.evidence_reader_sha256 !== reader)) {
      throw new Error('Native checkpoint identity mismatch');
    }
  }

  async health(): Promise<NativeModelHealth> {
    const config = this.configuration();
    try {
      const response = await this.request(new URL('/internal/health', config.base), {
        headers: { 'X-Stac-Key': config.key }, signal: AbortSignal.timeout(5000),
      });
      if (!response.ok) throw new Error('Native health unavailable');
      const value: unknown = await response.json();
      this.assertNative(value, config.checkpoint, config.reader);
      if (value.status !== 'ready') throw new Error('Native model not ready');
      return value;
    } catch {
      throw new ServiceUnavailableException('Expected native STAC checkpoint is not ready');
    }
  }

  async answer(question: string, history: string[] = [], scope: AssistantBotScope = {},
               remembered?: AssistantConversationContext | null): Promise<AssistantBotAnswer> {
    if (!Array.isArray(history) || history.length > 6 || history.some(item => typeof item !== 'string' || item.length > 2000)) {
      throw new BadRequestException('Invalid conversation history');
    }
    if (typeof question !== 'string' || !question.trim() || question.length > 1000) {
      throw new BadRequestException('Question must contain 1 to 1000 characters');
    }
    if ((scope.clear_map !== undefined && typeof scope.clear_map !== 'boolean') ||
        (scope.entity_id !== undefined && (typeof scope.entity_id !== 'string' || !scope.entity_id.trim() || scope.entity_id.length > 250)) ||
        (scope.map_selection !== undefined && (!validMapSelection(scope.map_selection) || !scope.entity_id ||
          (scope.decoding !== undefined && scope.decoding !== 'auto') || scope.region_key !== undefined ||
          scope.start !== undefined || scope.end !== undefined)) ||
        (scope.region_key !== undefined && (typeof scope.region_key !== 'string' || !scope.region_key.trim() || scope.region_key.length > 200)) ||
        (scope.decoding !== undefined && !['auto', 'raw', 'controlled'].includes(scope.decoding)) ||
        ((scope.start !== undefined || scope.end !== undefined) &&
          (typeof scope.start !== 'string' || typeof scope.end !== 'string' ||
           !/^\d{4}-\d{2}-01$/.test(scope.start) || !/^\d{4}-\d{2}-01$/.test(scope.end) || scope.start >= scope.end))) {
      throw new BadRequestException('Invalid native entity/time scope or decoding mode');
    }
    const { base, key, checkpoint, reader } = this.configuration();
    const timeoutMs = Number(this.env('STAC_REQUEST_TIMEOUT_MS') ?? 600_000);
    const budgetSeconds = Number(this.env('STAC_INFERENCE_TIMEOUT_SECONDS') ?? 540);
    if (!Number.isSafeInteger(timeoutMs) || !Number.isFinite(budgetSeconds) || timeoutMs > 2_147_483_647 ||
        budgetSeconds < 1 || budgetSeconds > 1800 || timeoutMs < budgetSeconds * 1000 + 30_000) {
      throw new ServiceUnavailableException('Invalid STAC timeout configuration');
    }
    const signal = AbortSignal.timeout(timeoutMs);
    try {
      const response = await this.request(new URL('/internal/answer', base), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Stac-Key': key },
        body: JSON.stringify({ question: question.trim(), history, timeout_seconds: budgetSeconds, ...scope,
          ...(remembered ? { conversation_context: remembered } : {}) }),
        signal,
      });
      if (response.status === 429) {
        throw new HttpException('Model đang xử lý câu hỏi trước. Vui lòng chờ rồi thử lại.', 429);
      }
      if (response.status === 504) {
        throw new GatewayTimeoutException('Model đã hết thời gian xử lý. Hãy thử câu hỏi ngắn hơn.');
      }
      if (response.status === 422) {
        if (scope.map_selection || remembered?.map_selection) {
          const body = await response.json().catch(() => null);
          throw new BadRequestException(typeof body?.detail === 'string' ? body.detail : 'Phạm vi bản đồ không hợp lệ.');
        }
        throw new BadRequestException('Câu hỏi hoặc phạm vi chưa phù hợp với native STAC_BOT; hãy rút ngắn câu hỏi hoặc kiểm tra vùng–thời gian.');
      }
      if (!response.ok) throw new Error('STAC upstream unavailable');
      const data: unknown = await response.json();
      this.assertNative(data, checkpoint, reader);
      const value = data as unknown as AssistantBotAnswer;
      if (typeof value.answer !== 'string' || !Array.isArray(value.sources) ||
          !Array.isArray(value.citations) || !Array.isArray(value.media) ||
          !['generated', 'insufficient_evidence'].includes(value.status) ||
          !['native_model', 'evidence_policy', 'database_query', 'evidence_reader'].includes(value.answer_origin) ||
          typeof value.citation_numbers_valid !== 'boolean') {
        throw new Error('Invalid STAC response');
      }
      return value;
    } catch (error) {
      if (error instanceof HttpException) throw error;
      if (signal.aborted) {
        throw new GatewayTimeoutException('Hết thời gian chờ dịch vụ AI; model có thể vẫn đang hoàn tất bước tính toán.');
      }
      throw new ServiceUnavailableException('STAC could not complete the request');
    }
  }
}
