import { TestBed } from '@angular/core/testing';
import { of } from 'rxjs';
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { AssistantBotPage } from './assistantbot.page';
import { HttpApiService } from '../../core/api/http-api.service';
import { AdminAuthService } from '../../data-access/services/auth/admin-auth.service';

describe('AssistantBot request wiring', () => {
  const post = vi.fn();
  let page: any;
  beforeEach(() => {
    post.mockReset().mockReturnValue(of({ answer: 'Nguồn', citations: [], media: [], model_version: 'test' }));
    TestBed.configureTestingModule({ providers: [
      { provide: HttpApiService, useValue: { post } },
      { provide: AdminAuthService, useValue: { isAuthenticated: () => true } },
    ] });
    page = TestBed.runInInjectionContext(() => new AssistantBotPage());
  });

  it('uses assistant routing without a manual entity id', () => {
    page.send('Cây Đầu lân có tên khoa học là gì?');
    expect(post.mock.calls[0][0]).toBe('assistant-bot/answer');
    expect(post.mock.calls[0][1].decoding).toBe('auto');
    expect(post.mock.calls[0][1].entity_id).toBeUndefined();
  });

  it('sends the natural language period without technical GEE fields', () => {
    page.send('Nhiệt độ tháng 6 năm 2024 của cây Đầu lân?');
    expect(post.mock.calls[0][1]).toEqual({
      question: 'Nhiệt độ tháng 6 năm 2024 của cây Đầu lân?', decoding: 'auto', session_id: null,
    });
  });

  it('retains the selected species for a follow-up about its environment', () => {
    post.mockReturnValueOnce(of({ answer: 'Hồ sơ', session_id: 'test-session',
      context: { entity_id: 'species:animal_db_vn:123' } }));
    page.send('Cho tôi thông tin về Ba ba gai');
    page.send('Loài này sống ở đâu?');
    expect(post.mock.calls[1][1]).toEqual({ question: 'Loài này sống ở đâu?', decoding: 'auto', session_id: 'test-session' });
  });

  it('selects an ambiguous candidate internally', () => {
    page.send('Báo gấm?', 'species:animal_db_vn:123');
    expect(post.mock.calls[0][1].entity_id).toBe('species:animal_db_vn:123');
  });

  it('honors image and coordinate restrictions on older stored replies', () => {
    const question = 'Cho thông tin về cây Ba bét lông? không cần cho hình ảnh và tọa độ?';
    const stored = { presentation: { show_media: true, show_map: true } };
    expect(page.showVisual(question, stored, 'show_media')).toBe(false);
    expect(page.showVisual(question, stored, 'show_map')).toBe(false);
    expect(page.showVisual('Cho xem ảnh Ba bét lông', stored, 'show_media')).toBe(true);
  });
  it('keeps the species and period in questions about a drawn area', () => {
    const selection = { kind: 'area', south: 10.30, north: 10.31, west: 106.24, east: 106.26 };
    page.chooseMap({ table: 'plant_db_vn', species_id: 'test', name: 'Đầu lân' }, { selection, label: 'Vùng khoanh' });
    post.mockReturnValueOnce(of({ answer: 'Số liệu tháng 6', session_id: 'test-session', context: {
      entity_id: 'species:plant_db_vn:test',
      map_selection: { ...selection, period: { start: '2024-06-01', end: '2024-07-01' } },
    } }));
    page.send('Nhiệt độ tháng 6 năm 2024?');
    expect(post.mock.calls[0][1]).toMatchObject({ entity_id: 'species:plant_db_vn:test', map_selection: selection });
    page.send('Độ ẩm đất thì sao?');
    expect(post.mock.calls[1][1]).toEqual({ question: 'Độ ẩm đất thì sao?', decoding: 'auto', session_id: 'test-session' });
  });

  it('sends the selected GBIF record and clears the selection with the conversation', () => {
    page.chooseMap({ table: 'animal_db_vn', species_id: 'test', name: 'Ba ba gai' },
      { selection: { kind: 'point', occurrence_key: '4516254619' }, label: 'Điểm ghi nhận' });
    page.send('Ghi nhận này có nguồn nào?');
    expect(post.mock.calls[0][1]).toMatchObject({
      entity_id: 'species:animal_db_vn:test', map_selection: { kind: 'point', occurrence_key: '4516254619' },
    });
    page.clear();
    expect(page.mapFocus()).toBeNull();
  });
});
