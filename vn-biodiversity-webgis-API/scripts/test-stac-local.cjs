/** Smoke check through Angular proxy, NestJS controller, native service and PostgreSQL. */
require('dotenv/config');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { randomUUID } = require('node:crypto');
const { UnauthorizedException } = require('@nestjs/common');
const { Test } = require('@nestjs/testing');
const { AssistantBotService } = require('../dist/src/assistant-bot/assistantbot.service.js');
const { AssistantBotController } = require('../dist/src/assistant-bot/assistantbot.controller.js');
const { AssistantChatService } = require('../dist/src/assistant-bot/assistant-chat.service.js');
const { PrismaService } = require('../dist/src/prisma/prisma.service.js');
const { STAC_ENV, STAC_FETCH } = require('../dist/src/assistant-bot/assistantbot.runtime.js');
const { JwtAuthGuard } = require('../dist/src/auth/guards/jwt-auth.guard.js');
const { AuthService } = require('../dist/src/auth/auth.service.js');

async function main() {
  const fixtureToken = randomUUID();
  const secondToken = randomUUID();
  const firstUser = randomUUID();
  const secondUser = randomUUID();
  const fixture = await Test.createTestingModule({
    controllers: [AssistantBotController],
    providers: [
      AssistantBotService, AssistantChatService, PrismaService,
      JwtAuthGuard,
      { provide: STAC_ENV, useValue: name => process.env[name] },
      { provide: STAC_FETCH, useValue: globalThis.fetch.bind(globalThis) },
      { provide: AuthService, useValue: { authenticateToken(token) {
        if (token !== fixtureToken && token !== secondToken) throw new UnauthorizedException();
        return { sub: token === fixtureToken ? firstUser : secondUser };
      } } },
    ],
  }).compile();
  const app = fixture.createNestApplication({ logger: false });
  const db = fixture.get(PrismaService);
  let fixtureCreated = false;
  try {
    await app.listen(3002, '127.0.0.1');
    await db.$executeRaw`
      INSERT INTO app_users (user_id, email, password_hash, is_active)
      VALUES (${firstUser}::uuid, ${firstUser + '@assistant-test.invalid'}, 'fixture-account-disabled', false)
    `;
    fixtureCreated = true;
    await run(fixtureToken, secondToken);
  } finally {
    if (fixtureCreated) {
      await db.$executeRaw`DELETE FROM app_users WHERE user_id = ${firstUser}::uuid AND email = ${firstUser + '@assistant-test.invalid'}`;
    }
    await app.close();
  }
}

async function run(fixtureToken, secondToken) {
  const proxy = 'http://localhost:4201';
  const url = proxy + '/api/assistant-bot';
  const headers = { Authorization: 'Bearer ' + fixtureToken, 'Content-Type': 'application/json' };
  const ui = await fetch(proxy + '/assistantbot');
  assert.equal(ui.status, 200);
  assert.match(await ui.text(), /<app-root/i);
  const unauthorized = await fetch(url + '/health');
  assert.equal(unauthorized.status, 401);
  const response = await fetch(url + '/health', { headers });
  assert.equal(response.status, 200);
  const health = await response.json();
  assert.equal(health.native_checkpoint_sha256,
    'd4548e0a1a985cf606aab4fecf9e677193dae7009211a8a240847791ba49f747');
  const jul = { start: '2024-06-01', end: '2024-07-01' };
  const area = { kind: 'area', south: 10.300275, north: 10.310275, west: 106.249042, east: 106.259042 };
  const point = { kind: 'point', occurrence_key: '4516254619' };
  const plant = 'species:plant_db_vn:PLANT-VN-01123';
  const cases = [
    { name: 'native_species', question: 'Cây Đầu lân có tên khoa học là gì?', scope: { decoding: 'raw' }, origin: 'native_model' },
    { name: 'source_species', question: 'Cây Đầu lân có sinh cảnh và công dụng gì?', scope: { decoding: 'controlled' }, origin: 'evidence_policy' },
    { name: 'ba_ba_gai', question: 'Cho tôi thông tin về con Ba ba gai?', scope: { decoding: 'auto' },
      scientificName: 'Palea steindachneri' },
    { name: 'ba_ba_nam_bo_text_only',
      question: 'cho thông tin con Ba ba nam bộ nhưng không cần hiện thị bản đồ hay hình ảnh chỉ cần text?',
      textOnly: true, ambiguous: true },
    { name: 'ba_ba_nam_bo_selected_text_only',
      question: 'cho thông tin con Ba ba nam bộ nhưng không cần hiện thị bản đồ hay hình ảnh chỉ cần text?',
      scope: { entity_id: 'species:animal_db_vn:ANIMAL-VN-00583' }, textOnly: true },
    { name: 'ba_ba_missing_environment', question: 'Nhiệt độ và độ ẩm không khí của Ba ba gai?', scope: { decoding: 'auto' },
      origin: 'evidence_policy', missingClimate: true },
    { name: 'auto_environment', question: 'Nhiệt độ và độ ẩm đất của cây Đầu lân tháng 6 năm 2024?', scope: { decoding: 'auto' },
      autoClimate: true },
    { name: 'map_point', question: 'Nhiệt độ ở điểm này?', scope: { entity_id: plant, map_selection: point },
      map: { kind: 'point', period_basis: 'occurrence_month', period_start: '2024-01-01', period_end: '2024-02-01' } },
    { name: 'map_area', question: 'Nhiệt độ trong vùng khoanh tháng 6 năm 2024?', scope: { entity_id: plant, map_selection: area },
      map: { kind: 'area', period_basis: 'question', period_start: jul.start, period_end: jul.end } },
    { name: 'map_area_followup', question: 'Độ ẩm đất thì sao?', scope: { entity_id: plant, map_selection: { ...area, period: jul } },
      map: { kind: 'area', period_basis: 'conversation', period_start: jul.start, period_end: jul.end } },
    { name: 'map_landcover', question: 'Tỷ lệ lớp phủ và mặt nước trong vùng tháng 6 năm 2024?',
      scope: { entity_id: plant, map_selection: area }, landcover: true },
    { name: 'wrong_species_point', question: 'Nhiệt độ ở điểm này?', scope: {
      entity_id: 'species:animal_db_vn:ANIMAL-VN-00584', map_selection: point }, rejected: true },
    { name: 'followup', question: 'Loài này có công dụng gì?', history: ['Cây Đầu lân có tên khoa học là gì?'], scope: { decoding: 'controlled' }, origin: 'evidence_policy' },
    { name: 'ambiguous_species', question: 'Cho thông tin về báo gấm?', scope: { decoding: 'raw' }, ambiguous: true },
    { name: 'statistics', question: 'Có bao nhiêu loài trong cơ sở dữ liệu?', origin: 'database_query' },
    { name: 'unknown_species', question: 'Cho thông tin loài XYZkhongtontai123?', scope: { decoding: 'raw' }, empty: true },
    { name: 'gee', question: 'NDVI trong vùng được chọn tháng 6 năm 2024 là bao nhiêu?', scope: {
      region_key: '185a4842012c2d9a613f6bef36b63e210400137c931f3fe22321177c3ada456d',
      start: '2024-06-01', end: '2024-07-01', decoding: 'controlled' }, environment: true },
  ];
  const results = [];
  for (const c of cases) {
    const start = Date.now();
    try {
      const response = await fetch(url + '/answer', {
        method: 'POST', headers,
        body: JSON.stringify({ question: c.question, history: c.history || [], ...c.scope }),
      });
      if (c.rejected) {
        assert.equal(response.status, 400);
        assert.match((await response.json()).message, /Điểm này không thuộc/);
        results.push({ name: c.name, transport_contract_passed: true, status: response.status });
        console.log(c.name + ': rejected a point from another species');
        continue;
      }
      assert.ok(response.ok, 'HTTP ' + response.status);
      const answer = await response.json();
      assert.equal(answer.native_checkpoint_sha256, health.native_checkpoint_sha256);
      const cited = new Set(Array.from(answer.answer.matchAll(/\[(\d+)\]/g), m => Number(m[1])));
      assert.deepEqual(answer.citations.map(x => x.number), answer.sources.filter(x => cited.has(x.number)).map(x => x.number));
      if (c.origin) assert.equal(answer.answer_origin, c.origin);
      if (c.textOnly) {
        assert.deepEqual(answer.presentation, { text_only: true, show_map: false, show_media: false });
        assert.deepEqual(answer.media, []);
        assert.deepEqual(answer.map_geojson.features, []);
        if (c.ambiguous) {
          assert.ok(answer.answer.includes('Amyda cartilaginea') && answer.answer.includes('Amyda ornata'));
        } else {
          assert.match(answer.species_profile?.name || '', /ba ba nam b/i);
          assert.ok(answer.citations.length);
        }
      }
      if (c.empty) {
        assert.equal(answer.status, 'insufficient_evidence');
        assert.equal(answer.sources.length, 0);
        assert.equal(answer.model_inference_executed, false);
      } else if (c.ambiguous) {
        assert.equal(answer.requires_entity_resolution, true);
        assert.ok(answer.candidates.length > 1);
      } else if (!c.missingClimate && !c.autoClimate) {
        assert.equal(answer.status, 'generated');
        assert.ok(answer.sources.length > 0);
        assert.equal(new Set(answer.sources.map(s => s.document_id)).size, answer.sources.length);
      }
      if (c.environment) {
        assert.equal(answer.environmental_series[0].region_key, c.scope.region_key);
        assert.ok(answer.environmental_series[0].records.length > 0);
      }
      if (c.scientificName) {
        assert.equal(answer.species?.scientific_name, c.scientificName);
        assert.ok(answer.answer.includes(c.scientificName));
        assert.ok(answer.sources.some(s => s.url?.includes('palea-steindachneri')));
        assert.ok(answer.sources.every(s => !/justicia|cynanchum|dendrobium/i.test(s.url || '')));
        assert.equal(answer.species_profile.url, '/species/animal_db_vn/ANIMAL-VN-00584');
        assert.ok(answer.citations.some(s => s.project_url === answer.species_profile.url));
        assert.equal(answer.species_profile.occurrence_count, 4);
        const asset = await fetch('http://127.0.0.1:3001' + answer.media[0].url.replace(/^\/api/, ''));
        assert.equal(asset.status, 200);
        assert.match(asset.headers.get('content-type'), /^image\//);
        await asset.arrayBuffer();
        const map = await fetch('http://127.0.0.1:3001/occurrences' + answer.species_profile.url);
        assert.equal(map.status, 200);
        assert.ok((await map.json()).points.length > 0);
      }
      if (c.missingClimate) {
        assert.equal(answer.environmental_metrics.length, 0);
        assert.ok(answer.environmental_context.missing.includes('Độ ẩm tương đối không khí'));
      }
      if (c.autoClimate) {
        assert.ok(answer.environmental_metrics.some(m => m.variable === 'air_temperature_c' && m.unit === '°C'));
        assert.ok(answer.environmental_metrics.some(m => m.variable === 'soil_water_0_7cm' && m.unit === 'm³/m³'));
        assert.ok(answer.environmental_metrics.every(m => m.period_start === '2024-06-01' && m.period_end === '2024-07-01'));
      }
      if (c.map) {
        for (const [key, expected] of Object.entries(c.map)) assert.equal(answer.map_context[key], expected);
        assert.ok(answer.environmental_metrics.length > 0);
        assert.ok(answer.environmental_metrics.every(m => m.source_url && m.period_start >= c.map.period_start &&
          m.period_end <= c.map.period_end));
        assert.ok(answer.answer_diagnostics.native_attempted);
        if (answer.answer_origin === 'evidence_policy') {
          assert.ok(answer.citations.some(s => s.source_name.includes('GBIF') && s.project_url));
        } else {
          assert.equal(answer.groundedness_verified, true);
        }
        const metric = answer.environmental_metrics[0];
        assert.ok(answer.answer.toLowerCase().includes(metric.label.toLowerCase() + ' ghi nhận'));
        assert.ok(answer.citations.some(s => s.url === metric.source_url));
      }
      if (c.landcover) {
        assert.ok(answer.environmental_metrics.every(m => m.source_name === 'dynamic_world' && m.unit === '%' &&
          m.value >= 0 && m.value <= 100));
        assert.ok(answer.environmental_metrics.length || answer.environmental_context.missing.length);
      }
      results.push({ name: c.name, transport_contract_passed: true, milliseconds: Date.now() - start,
        question: c.question, answer_text: answer.answer, origin: answer.answer_origin,
        presentation: answer.presentation, generation: answer.answer_diagnostics,
        map_context: answer.map_context, environmental_metrics: answer.environmental_metrics,
        sources: answer.sources.map(s => ({ title: s.title, url: s.url, number: s.number })),
        citations: answer.citations.map(s => s.number),
        ...(c.name === 'native_species' ? { content_check: {
          expected_name_from_species_record: answer.species?.scientific_name,
          mentions_name_from_species_record: !!answer.species?.scientific_name && answer.answer.toLowerCase().includes(answer.species.scientific_name.toLowerCase()),
        }} : {}),
      });
      console.log(c.name + ': transport OK; origin=' + answer.answer_origin);
    } catch (error) {
      results.push({ name: c.name, transport_contract_passed: false, error: error.message });
      console.log(c.name + ': FAILED (' + error.message + ')');
    }
  }
  const chatName = 'persistent_chat_and_account_isolation';
  try {
    async function ask(body, token = fixtureToken) {
      return fetch(url + '/answer', { method: 'POST',
        headers: { ...headers, Authorization: 'Bearer ' + token }, body: JSON.stringify(body) });
    }
    const seeded = await ask({ session_id: null, question: 'Nhiệt độ trong vùng khoanh tháng 6 năm 2024?',
      entity_id: plant, map_selection: area });
    assert.ok(seeded.ok, 'Starting chat HTTP ' + seeded.status);
    const seed = await seeded.json();
    assert.ok(seed.session_id);
    const continued = await ask({ session_id: seed.session_id, question: 'Độ ẩm đất thì sao?', history: ['Loài khác'] });
    assert.ok(continued.ok, 'Continuing chat HTTP ' + continued.status);
    const next = await continued.json();
    assert.equal(next.map_context.period_basis, 'conversation');
    assert.equal(next.map_context.period_start, jul.start);
    assert.ok(next.environmental_metrics.some(metric => metric.variable === 'soil_water_0_7cm'));
    const latest = await fetch(url + '/chat/latest', { headers });
    assert.equal(latest.status, 200);
    const restored = await latest.json();
    assert.equal(restored.session_id, seed.session_id);
    assert.equal(restored.turn_count, 2);
    assert.equal(restored.turns[1].result.context.map_selection.period.start, jul.start);
    const forbidden = await ask({ session_id: seed.session_id, question: 'Độ ẩm đất thì sao?' }, secondToken);
    assert.equal(forbidden.status, 404);
    results.push({ name: chatName, transport_contract_passed: true, stored_turns: restored.turn_count,
      period_basis: next.map_context.period_basis, other_account_http: forbidden.status });
    console.log(chatName + ': persisted, restored, isolated');
  } catch (error) {
    results.push({ name: chatName, transport_contract_passed: false, error: error.message });
    console.log(chatName + ': FAILED (' + error.message + ')');
  }
  const report = { created_at: new Date().toISOString(), health, results,
    ui_http: ui.status, proxy_http_without_login: unauthorized.status, proxy_health_http_with_fixture: response.status,
    authenticated_browser_test_executed: false, training_executed: false,
    scope: 'HTTP through Angular proxy, isolated NestJS controller with test-only auth provider, real native model and PostgreSQL.' };
  const output = path.resolve('../vn-biodiversity-webgis-LLM-Training/artifacts/evaluation/ai08-assistant-chat-local-d4548e0a1a98');
  fs.mkdirSync(output, { recursive: true });
  fs.writeFileSync(path.join(output, 'integration.json'), JSON.stringify(report, null, 2));
  console.log('Passed:', results.filter(r => r.transport_contract_passed).length + '/' + results.length);
  console.log('Native content check:', JSON.stringify(results.find(r => r.name === 'native_species')?.content_check));
  if (results.some(r => !r.transport_contract_passed)) process.exitCode = 1;
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });
