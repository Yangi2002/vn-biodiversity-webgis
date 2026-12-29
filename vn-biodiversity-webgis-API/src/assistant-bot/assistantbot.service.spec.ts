import { BadRequestException, GatewayTimeoutException, HttpException, ServiceUnavailableException } from '@nestjs/common';
import { AssistantBotService } from './assistantbot.service';

describe('Native AssistantBotService', () => {
  const sha = 'a'.repeat(64);
  const identity = { model_id: 'stac-bot', model_kind: 'native_transformer', native_checkpoint_sha256: sha,
    model_version: 'source-fit-experimental', experimental: true };
  const answer = { ...identity, answer: 'Màu xanh. [1]', sources: [], citations: [], media: [],
    status: 'generated', answer_origin: 'native_model', citation_numbers_valid: true };
  let environment: Record<string, string | undefined>;
  let service: AssistantBotService;
  let fetchMock: jest.Mock;

  beforeEach(() => {
    // Isolated fixtures: these values never touch .env, process.env or a real service.
    environment = {
      STAC_SERVICE_URL: 'https://stac.test',
      STAC_INTERNAL_KEY: 'test-only-internal-key-never-use-in-production',
      STAC_EXPECTED_CHECKPOINT_SHA256: sha,
    };
    fetchMock = jest.fn().mockResolvedValue({ ok: true, status: 200, json: async () => answer });
    service = new AssistantBotService(name => environment[name], fetchMock);
  });

  it('forwards bounded history and explicit region/time/decoding scope', async () => {
    const result = await service.answer('  Báo gấm ở đâu?  ', ['Báo gấm có sinh cảnh gì?'], {
      entity_id: 'species:animal_db_vn:x', region_key: 'vn-region', start: '2024-01-01', end: '2024-02-01', decoding: 'raw',
    });
    expect(result.native_checkpoint_sha256).toBe(sha);
    expect(fetchMock.mock.calls[0][0].pathname).toBe('/internal/answer');
    const request = fetchMock.mock.calls[0][1];
    expect(request.headers['X-Stac-Key']).toBe(environment.STAC_INTERNAL_KEY);
    expect(JSON.parse(request.body)).toMatchObject({ question: 'Báo gấm ở đâu?',
      history: ['Báo gấm có sinh cảnh gì?'], entity_id: 'species:animal_db_vn:x',
      region_key: 'vn-region', start: '2024-01-01', end: '2024-02-01', decoding: 'raw' });
  });

  it.each([
    { ...answer, native_checkpoint_sha256: 'b'.repeat(64) },
    { ...answer, model_kind: 'external_base_model' },
    { ...answer, native_checkpoint_sha256: undefined },
  ])('rejects a wrong or legacy model identity', async value => {
    fetchMock.mockResolvedValue({ ok: true, json: async () => value });
    await expect(service.answer('Báo gấm ở đâu?')).rejects.toBeInstanceOf(ServiceUnavailableException);
  });

  it('refuses to fetch without an expected native checkpoint', async () => {
    delete environment.STAC_EXPECTED_CHECKPOINT_SHA256;
    await expect(service.answer('Báo gấm?')).rejects.toBeInstanceOf(ServiceUnavailableException);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('accepts a natural question without any manually entered entity id', async () => {
    await service.answer('Cho tôi thông tin về báo gấm?');
    const payload = JSON.parse(fetchMock.mock.calls[0][1].body);
    expect(payload.question).toBe('Cho tôi thông tin về báo gấm?');
    expect(payload.entity_id).toBeUndefined();
    expect(String(fetchMock.mock.calls[0][0])).toContain('stac.test');
  });

  it('preserves database statistics as a distinct answer origin', async () => {
    fetchMock.mockResolvedValue({ ok: true, json: async () => ({ ...answer,
      answer_origin: 'database_query', statistics: { distinct_source_names: 12 } }) });
    const result = await service.answer('Việt Nam có bao nhiêu loài trong CSDL?');
    expect(result.answer_origin).toBe('database_query');
  });

  it('rejects invalid history/scope before any request', async () => {
    await expect(service.answer('Q', Array(7).fill('old'))).rejects.toBeInstanceOf(BadRequestException);
    await expect(service.answer('Q', [], { start: '2024-01-01' })).rejects.toBeInstanceOf(BadRequestException);
    await expect(service.answer('Q', [], { start: '2024-03-01', end: '2024-02-01' })).rejects.toBeInstanceOf(BadRequestException);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([[429, HttpException], [504, GatewayTimeoutException], [422, BadRequestException], [500, ServiceUnavailableException]])(
    'maps upstream status %s', async (status, errorType) => {
      fetchMock.mockResolvedValue({ ok: false, status });
      await expect(service.answer('Q')).rejects.toBeInstanceOf(errorType);
    },
  );

  it('health checks the checkpoint without sending a generation request', async () => {
    fetchMock.mockResolvedValue({ ok: true, json: async () => ({ ...identity, status: 'ready' }) });
    expect((await service.health()).native_checkpoint_sha256).toBe(sha);
    expect(fetchMock.mock.calls[0][0].pathname).toBe('/internal/health');
    expect(fetchMock.mock.calls[0][1].body).toBeUndefined();
  });
});
