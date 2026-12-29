import { isPlatformBrowser } from '@angular/common';
import { HttpEvent, HttpInterceptorFn, HttpResponse } from '@angular/common/http';
import { inject, Injectable, PLATFORM_ID } from '@angular/core';
import { defer, finalize, Observable, of, shareReplay, tap } from 'rxjs';

interface Entry {
  response: HttpResponse<unknown>;
  expiresAt: number;
}

// Only JSON reads with bounded lifetimes. Session-specific records stay in memory.
const rules: [RegExp, number][] = [
  [/^\/api\/stats\/(region-options|reserve-options)$/, 300_000],
  [/^\/api\/stats\/(dashboard|summary)$/, 120_000],
  [/^\/api\/occurrences\/map\/(overview|cell-detail)$/, 90_000],
  [/^\/api\/occurrences\/species\/[^/]+\/[^/]+$/, 30_000],
  [/^\/api\/species\/(search|[^/]+\/[^/]+)$/, 60_000],
  [/^\/api\/(taxonomy|conservation|national-parks|nature-reserves)\//, 60_000],
];

@Injectable({ providedIn: 'root' })
export class WebgisReadCache {
  private readonly entries = new Map<string, Entry>();
  private readonly pending = new Map<string, Observable<HttpEvent<unknown>>>();
  private authorization: string | null = null;
  private readonly maxEntries = 80;

  clear() {
    this.entries.clear();
    this.pending.clear();
  }

  read(key: string, authorization: string | null, ttl: number, fetch: () => Observable<HttpEvent<unknown>>) {
    if (authorization !== this.authorization) {
      this.clear();
      this.authorization = authorization;
    }

    const entry = this.entries.get(key);
    if (entry && entry.expiresAt > Date.now()) {
      this.entries.delete(key);
      this.entries.set(key, entry);
      return of(entry.response.clone());
    }
    this.entries.delete(key);
    const active = this.pending.get(key);
    if (active) return active;

    const request = defer(fetch).pipe(
      tap(event => {
        if (!(event instanceof HttpResponse) || !event.ok || this.pending.get(key) !== request) return;
        if (this.entries.size >= this.maxEntries) {
          const oldest = this.entries.keys().next().value;
          if (oldest !== undefined) this.entries.delete(oldest);
        }
        this.entries.set(key, { response: event, expiresAt: Date.now() + ttl });
      }),
      finalize(() => {
        if (this.pending.get(key) === request) this.pending.delete(key);
      }),
      shareReplay({ bufferSize: 1, refCount: true }),
    );
    this.pending.set(key, request);
    return request;
  }
}

export const webgisReadCacheInterceptor: HttpInterceptorFn = (request, next) => {
  if (!isPlatformBrowser(inject(PLATFORM_ID))) return next(request);
  const cache = inject(WebgisReadCache);
  if (request.method !== 'GET') {
    if (!/^\/api\/(auth|data-governance|users|editor)\//.test(request.url)) return next(request);
    return next(request).pipe(tap(event => {
      if (event instanceof HttpResponse) cache.clear();
    }));
  }
  const rule = rules.find(([pattern]) => pattern.test(request.url));
  if (!rule || request.responseType !== 'json' || request.reportProgress) return next(request);
  return defer(() => cache.read(request.urlWithParams, request.headers.get('Authorization'), rule[1], () => next(request)));
};
