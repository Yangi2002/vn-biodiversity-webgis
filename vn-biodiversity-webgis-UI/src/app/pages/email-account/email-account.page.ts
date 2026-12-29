import { isPlatformBrowser } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import { Component, PLATFORM_ID, inject } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { finalize } from 'rxjs';
import { AdminAuthService } from '../../data-access/services/auth/admin-auth.service';

@Component({
  selector: 'app-email-account-page', imports: [FormsModule, RouterLink],
  styleUrl: '../login/login.page.css',
  template: `
    <main class="login-page"><section class="login-card">
      <a class="login-brand" routerLink="/">VN Biodiversity WebGIS</a>
      <div class="login-copy"><h1>{{ title }}</h1></div>
      @if (message) { <p role="status" aria-live="polite">{{ message }}</p> }
      @if (error) { <p class="login-error" role="alert">{{ error }}</p> }
      @if (!complete) {
        <form class="login-form" (ngSubmit)="submit()">
          @if (mode === 'forgot-password') {
            <label>Email<input name="email" type="email" [(ngModel)]="email" autocomplete="email" maxlength="254" required /></label>
          }
          @if (mode === 'reset-password') {
            <label>Mật khẩu mới<input name="password" type="password" [(ngModel)]="password" autocomplete="new-password" minlength="8" maxlength="128" required /></label>
            <label>Xác nhận mật khẩu<input name="confirmPassword" type="password" [(ngModel)]="confirmPassword" autocomplete="new-password" minlength="8" maxlength="128" required /></label>
          }
          <button type="submit" [disabled]="busy || missingToken">{{ busy ? 'Đang xử lý...' : mode === 'verify-email' ? 'Xác thực email' : mode === 'reset-password' ? 'Lưu mật khẩu mới' : 'Gửi email' }}</button>
        </form>
      }
      <p class="login-register"><a routerLink="/login">Đăng nhập</a></p>
    </section></main>`,
})
export class EmailAccountPage {
  private readonly auth = inject(AdminAuthService);
  private readonly route = inject(ActivatedRoute);
  readonly mode = this.route.snapshot.data['mode'] as string;
  readonly title = ({ 'forgot-password': 'Quên mật khẩu', 'verify-email': 'Xác thực email', 'reset-password': 'Đặt lại mật khẩu' } as Record<string, string>)[this.mode];
  email = ''; password = ''; confirmPassword = ''; busy = false; complete = false; missingToken = false;
  message = '';
  error = ''; private token = '';
  constructor() {
    if (['verify-email', 'reset-password'].includes(this.mode) && isPlatformBrowser(inject(PLATFORM_ID))) {
      this.token = new URLSearchParams(window.location.hash.slice(1)).get('token') ?? '';
      window.history.replaceState(window.history.state, '', window.location.pathname);
      this.missingToken = !/^[A-Za-z0-9_-]{43}$/.test(this.token);
      if (this.missingToken) this.error = 'Liên kết không hợp lệ. Vui lòng yêu cầu gửi lại email.';
    }
  }
  submit() {
    if (this.busy || this.missingToken) return;
    if (this.mode === 'reset-password' && this.password !== this.confirmPassword) {
      this.error = 'Mật khẩu xác nhận không khớp.'; return;
    }
    this.busy = true; this.error = '';
    const body = this.mode === 'verify-email' ? { token: this.token }
      : this.mode === 'reset-password' ? { token: this.token, password: this.password, confirmPassword: this.confirmPassword } : { email: this.email };
    this.auth.emailAction(this.mode, body).pipe(finalize(() => this.busy = false)).subscribe({
      next: result => {
        this.complete = true; this.token = this.password = this.confirmPassword = '';
        this.message = result.message ?? (this.mode === 'verify-email' ? 'Email đã được xác thực. Bạn có thể đăng nhập.' : 'Đã đặt lại mật khẩu và thu hồi các phiên cũ. Vui lòng đăng nhập lại.');
        if (['verify-email', 'reset-password'].includes(this.mode)) this.auth.logout();
      },
      error: (error: HttpErrorResponse) => this.error = typeof error.error?.message === 'string' ? error.error.message : 'Chưa thể xử lý yêu cầu. Vui lòng thử lại.',
    });
  }
}
