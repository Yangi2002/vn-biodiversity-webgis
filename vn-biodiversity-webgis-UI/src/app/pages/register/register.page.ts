import { HttpErrorResponse } from '@angular/common/http';
import { Component, inject } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { finalize } from 'rxjs';
import type { RegisterRequest } from '../../data-access/models/auth/auth.model';
import { AdminAuthService } from '../../data-access/services/auth/admin-auth.service';

@Component({
  selector: 'app-register-page',
  imports: [FormsModule, RouterLink],
  templateUrl: './register.page.html',
  styleUrl: './register.page.css',
})
export class RegisterPage {
  private readonly auth = inject(AdminAuthService);

  form: RegisterRequest = {
    displayName: '',
    email: '',
    birthDate: '',
    gender: 'male',
    phone: '',
    password: '',
    confirmPassword: '',
  };
  isSubmitting = false;
  errorMessage = '';
  registeredEmail = '';
  isResending = false;
  resendMessage = '';

  submit() {
    if (this.isSubmitting || this.registeredEmail) return;
    if (this.form.password !== this.form.confirmPassword) {
      this.errorMessage = 'Mật khẩu xác nhận không khớp.';
      return;
    }

    this.isSubmitting = true;
    this.errorMessage = '';
    const request = { ...this.form, email: this.form.email.trim().toLowerCase() };
    this.auth.register(request).pipe(finalize(() => (this.isSubmitting = false))).subscribe({
      next: () => {
        this.registeredEmail = request.email;
        this.form.password = '';
        this.form.confirmPassword = '';
      },
      error: (error: HttpErrorResponse) => {
        this.errorMessage = typeof error.error?.message === 'string' ? error.error.message : 'Chưa thể đăng ký tài khoản.';
      },
    });
  }

  resendVerification() {
    if (!this.registeredEmail || this.isResending) return;
    this.isResending = true;
    this.errorMessage = this.resendMessage = '';
    this.auth.emailAction('resend-verification', { email: this.registeredEmail })
      .pipe(finalize(() => this.isResending = false)).subscribe({
        next: response => this.resendMessage = response.message ?? 'Yêu cầu gửi lại đã được tiếp nhận. Vui lòng kiểm tra hộp thư.',
        error: (error: HttpErrorResponse) => {
          this.errorMessage = typeof error.error?.message === 'string' ? error.error.message : 'Chưa thể gửi lại email. Vui lòng thử lại.';
        },
      });
  }
}
