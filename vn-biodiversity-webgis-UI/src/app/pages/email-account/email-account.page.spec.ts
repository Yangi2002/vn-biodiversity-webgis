import { PLATFORM_ID } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { ActivatedRoute } from '@angular/router';
import { Subject, of } from 'rxjs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { EmailAccountPage } from './email-account.page';
import { AdminAuthService } from '../../data-access/services/auth/admin-auth.service';

describe('Email account links', () => {
  const auth = { emailAction: vi.fn(), logout: vi.fn() };
  const token = 'a'.repeat(43);
  function page(mode: string, platform = 'browser') {
    TestBed.configureTestingModule({ providers: [
      { provide: AdminAuthService, useValue: auth },
      { provide: ActivatedRoute, useValue: { snapshot: { data: { mode } } } },
      { provide: PLATFORM_ID, useValue: platform },
    ] });
    return TestBed.runInInjectionContext(() => new EmailAccountPage());
  }
  beforeEach(() => { vi.clearAllMocks(); window.history.replaceState({}, '', '/verify-email#token='+token); });
  afterEach(() => { TestBed.resetTestingModule(); window.history.replaceState({}, '', '/'); });

  it('removes the link token from browser history and waits for explicit confirmation', () => {
    const component = page('verify-email');
    expect(window.location.hash).toBe('');
    expect(auth.emailAction).not.toHaveBeenCalled();
    auth.emailAction.mockReturnValue(of({ success:true }));
    component.submit();
    expect(auth.emailAction).toHaveBeenCalledWith('verify-email', { token });
    expect(auth.logout).toHaveBeenCalledOnce();
    expect(component.complete).toBe(true);
  });

  it('blocks invalid links without making an API request', () => {
    window.history.replaceState({}, '', '/reset-password#token=invalid');
    const component = page('reset-password');
    component.submit();
    expect(auth.emailAction).not.toHaveBeenCalled();
    expect(component.missingToken).toBe(true);
  });

  it('rejects mismatched passwords and prevents duplicate submissions while awaiting the response', () => {
    const component = page('reset-password');
    component.password='new-password123'; component.confirmPassword='different';
    component.submit(); expect(auth.emailAction).not.toHaveBeenCalled();
    component.confirmPassword=component.password;
    const response = new Subject(); auth.emailAction.mockReturnValue(response);
    component.submit(); component.submit(); expect(auth.emailAction).toHaveBeenCalledOnce();
    response.next({ success:true }); response.complete();
    expect(component.password).toBe(''); expect(component.confirmPassword).toBe('');
  });

  it('does not consume a token during server rendering', () => {
    page('verify-email','server');
    expect(auth.emailAction).not.toHaveBeenCalled();
    expect(window.location.hash).toContain(token);
  });
});
