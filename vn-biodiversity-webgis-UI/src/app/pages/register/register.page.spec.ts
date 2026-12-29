import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { Subject, of } from 'rxjs';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AdminAuthService } from '../../data-access/services/auth/admin-auth.service';
import { RegisterPage } from './register.page';

describe('Registration confirmation', () => {
  const auth = { register: vi.fn(), emailAction: vi.fn() };
  beforeEach(async () => {
    vi.clearAllMocks();
    await TestBed.configureTestingModule({
      imports: [RegisterPage],
      providers: [provideRouter([]), { provide: AdminAuthService, useValue: auth }],
    }).compileComponents();
  });

  it('shows confirmation without asking for the email again or requesting a second email', async () => {
    auth.register.mockReturnValue(of({ success: true }));
    const fixture = TestBed.createComponent(RegisterPage);
    const page = fixture.componentInstance;
    page.form.email = 'Member@example.test';
    page.form.password = page.form.confirmPassword = 'Password123';
    page.submit();
    fixture.detectChanges();
    await fixture.whenStable();
    expect(fixture.nativeElement.textContent).toContain('member@example.test');
    expect(fixture.nativeElement.querySelector('input[type=email]')).toBeNull();
    expect(auth.register).toHaveBeenCalledOnce();
    expect(auth.emailAction).not.toHaveBeenCalled();
    expect(page.form.password).toBe('');
    page.submit();
    expect(auth.register).toHaveBeenCalledOnce();
  });

  it('resends using the submitted address and blocks duplicate resend requests', () => {
    auth.register.mockReturnValue(of({ success: true }));
    const fixture = TestBed.createComponent(RegisterPage);
    const page = fixture.componentInstance;
    page.form.email = 'member@example.test';
    page.form.password = page.form.confirmPassword = 'Password123';
    page.submit();
    page.form.email = 'edited@example.test';
    const response = new Subject();
    auth.emailAction.mockReturnValue(response);
    page.resendVerification();
    page.resendVerification();
    expect(auth.emailAction).toHaveBeenCalledExactlyOnceWith('resend-verification', { email: 'member@example.test' });
    response.next({ success: true, message: 'Đã tiếp nhận.' });
    response.complete();
    expect(page.resendMessage).toBe('Đã tiếp nhận.');
    expect(page.isResending).toBe(false);
  });
});
