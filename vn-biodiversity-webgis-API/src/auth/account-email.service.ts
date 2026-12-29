import { BadRequestException, HttpException, Injectable } from '@nestjs/common';
import { createHash, randomBytes } from 'node:crypto';
import { PrismaService } from '../prisma/prisma.service';
import { MailService } from '../mail/mail.service';
import { isUniqueViolation } from './database-errors';

export const EMAIL_REQUEST_ACCEPTED = {
  success: true,
  message:
    'Nếu tài khoản phù hợp, email hướng dẫn sẽ được gửi. Vui lòng kiểm tra cả thư rác.',
};
type Purpose = 'verify-email' | 'reset-password';
const hash = (value: string) =>
  createHash('sha256').update(value).digest('hex');

@Injectable()
export class AccountEmailService {
  constructor(
    private readonly prisma: PrismaService,
    private readonly mail: MailService,
  ) {}

  async rateLimit(action: string, ip: string, email = '') {
    // Shared PostgreSQL counters survive restarts and multiple API instances.
    const keys = [
      { key: `${action}:ip:${hash(ip)}`, limit: 30 },
      ...(email ? [{ key: `${action}:email:${hash(email)}`, limit: 5 }] : []),
    ];
    for (const { key, limit } of keys) {
      const rows = await this.prisma.$queryRaw<{ hits: number }[]>`
        INSERT INTO auth_rate_limits(bucket,hits,expires_at) VALUES (${key},1,now()+interval '15 minutes')
        ON CONFLICT(bucket) DO UPDATE SET
          hits=CASE WHEN auth_rate_limits.expires_at<=now() THEN 1 ELSE auth_rate_limits.hits+1 END,
          expires_at=CASE WHEN auth_rate_limits.expires_at<=now() THEN now()+interval '15 minutes' ELSE auth_rate_limits.expires_at END
        RETURNING hits`;
      if (rows[0].hits > limit)
        throw new HttpException(
          'Thao tác quá nhiều lần. Vui lòng thử lại sau 15 phút.',
          429,
        );
    }
  }

  private appUrl() {
    const url = new URL(process.env.PUBLIC_APP_URL || 'http://localhost:4200');
    if (
      !['https:', 'http:'].includes(url.protocol) ||
      url.username ||
      url.password ||
      (process.env.NODE_ENV === 'production' && url.protocol !== 'https:')
    )
      throw new Error('Invalid PUBLIC_APP_URL');
    return url.origin;
  }

  async request(email: string, purpose: Purpose) {
    const rows = await this.prisma.$queryRaw<{ userId: string }[]>`
      SELECT user_id::text AS "userId" FROM app_users WHERE lower(email)=lower(${email}) AND is_active
        AND (${purpose}='reset-password' AND email_verified_at IS NOT NULL OR ${purpose}='verify-email' AND email_verified_at IS NULL) LIMIT 1`;
    if (rows[0]) await this.issue(rows[0].userId, purpose);
    return EMAIL_REQUEST_ACCEPTED;
  }

  async issue(userId: string, purpose: Purpose, targetEmail?: string) {
    const token = randomBytes(32).toString('base64url');
    const minutes = purpose === 'verify-email' ? 24 * 60 : 30;
    const url = `${this.appUrl()}/${purpose}#token=${token}`;
    await this.prisma.$transaction(async (tx) => {
      const users = await tx.$queryRaw<{ email: string; verified: boolean }[]>`
        SELECT email, email_verified_at IS NOT NULL AS verified FROM app_users WHERE user_id=${userId}::uuid AND is_active FOR UPDATE`;
      if (!users[0] || (purpose === 'reset-password' && !users[0].verified)) return;
      if (purpose === 'verify-email' && users[0].verified && !targetEmail) return;
      const email = targetEmail ?? users[0].email;
      await tx.$executeRaw`UPDATE account_email_tokens SET used_at=now() WHERE user_id=${userId}::uuid AND purpose=${purpose} AND used_at IS NULL`;
      // Retire queued links replaced by resend; retain delivery audit without the secret URL.
      await tx.$executeRaw`UPDATE email_outbox SET status='failed',last_error='SUPERSEDED',payload='{}'::jsonb
        WHERE recipient=${email} AND template=${purpose} AND status='pending'`;
      await tx.$executeRaw`INSERT INTO account_email_tokens(token_hash,user_id,purpose,email,expires_at)
        VALUES (${hash(token)},${userId}::uuid,${purpose},${email},now()+${minutes}*interval '1 minute')`;
      await this.mail.enqueue(email, purpose, { url, minutes }, tx);
    });
  }

  async consume(token: unknown, purpose: Purpose, passwordHash?: string) {
    if (typeof token !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(token))
      this.invalidToken();
    return this.prisma
      .$transaction(async (tx) => {
        // Lock user first everywhere to serialize resend, reset and verification together.
        const users = await tx.$queryRaw<
          { userId: string }[]
        >`SELECT u.user_id::text AS "userId" FROM app_users u
        JOIN account_email_tokens t ON t.user_id=u.user_id WHERE t.token_hash=${hash(token as string)} AND u.is_active FOR UPDATE OF u`;
        if (!users[0]) this.invalidToken();
        const tokens = await tx.$queryRaw<
          { email: string }[]
        >`UPDATE account_email_tokens SET used_at=now()
        WHERE token_hash=${hash(token as string)} AND user_id=${users[0].userId}::uuid AND purpose=${purpose}
          AND used_at IS NULL AND expires_at>now() RETURNING email`;
        if (!tokens[0]) this.invalidToken();
        const email = tokens[0].email;
        if (purpose === 'verify-email') {
          await tx.$executeRaw`UPDATE app_users SET email=${email},email_verified_at=now(),updated_at=now() WHERE user_id=${users[0].userId}::uuid`;
          await this.mail.enqueue(email, 'verified', {}, tx);
        } else {

          if (!passwordHash)
            throw new BadRequestException('Thiếu mật khẩu mới.');
          const count =
            await tx.$executeRaw`UPDATE app_users SET password_hash=${passwordHash},updated_at=now()
          WHERE user_id=${users[0].userId}::uuid AND lower(email)=lower(${email}) AND email_verified_at IS NOT NULL`;
          if (!count) this.invalidToken();
          await tx.$executeRaw`UPDATE account_email_tokens SET used_at=now() WHERE user_id=${users[0].userId}::uuid AND used_at IS NULL`;
          await this.mail.enqueue(email, 'password-changed', {}, tx);
        }
        await tx.$executeRaw`UPDATE auth_sessions SET revoked_at=COALESCE(revoked_at,now()) WHERE user_id=${users[0].userId}::uuid`;
        return { success: true };
      }).catch(error => {
        if (isUniqueViolation(error)) throw new BadRequestException('Email này đã được sử dụng. Vui lòng yêu cầu xác thực địa chỉ khác.');
        throw error;
      });
  }

  private invalidToken(): never {
    throw new BadRequestException(
      'Liên kết không hợp lệ, đã hết hạn hoặc đã được sử dụng.',
    );
  }
}
