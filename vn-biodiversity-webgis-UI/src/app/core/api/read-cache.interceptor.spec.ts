import { HttpResponse } from '@angular/common/http';
import { firstValueFrom, of, Subject, throwError } from 'rxjs';
import { describe, expect, it, vi } from 'vitest';
import { WebgisReadCache } from './read-cache.interceptor';

describe('WebgisReadCache', () => {
  it('shares one request, reuses a completed response and isolates sessions', async () => {
    const cache = new WebgisReadCache();
    const source = new Subject<HttpResponse<string>>();
    const fetch = vi.fn(() => source);
    const read = () => cache.read('/api/species/animal/1', 'session-a', 30_000, fetch);
    const first = firstValueFrom(read());
    const second = firstValueFrom(read());
    source.next(new HttpResponse({ body: 'first' }));
    source.complete();
    await Promise.all([first, second, firstValueFrom(read())]);
    expect(fetch).toHaveBeenCalledTimes(1);
    const other = new HttpResponse({ body: 'second' });
    expect(await firstValueFrom(cache.read('/api/species/animal/1', null, 30_000, () => of(other)))).toEqual(other);
  });

  it('does not reuse failed or expired reads', async () => {
    const cache = new WebgisReadCache();
    const read = () => cache.read('/api/stats/dashboard', null, 0, fetch);
    const fetch = vi.fn(() => of(new HttpResponse({ body: 'ok' })));
    await expect(firstValueFrom(cache.read('/api/stats/dashboard', null, 1000, () => throwError(() => new Error())))).rejects.toThrow();
    await firstValueFrom(read());
    await firstValueFrom(read());
    expect(fetch).toHaveBeenCalledTimes(2);
  });
});
