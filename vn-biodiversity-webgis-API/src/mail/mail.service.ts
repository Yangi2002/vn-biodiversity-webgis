import {
  Injectable,
  Logger,
  OnModuleInit,
  OnModuleDestroy,
} from '@nestjs/common';
import { Prisma } from '@prisma/client';
import { createTransport, Transporter } from 'nodemailer';
import { PrismaService } from '../prisma/prisma.service';
import { renderMail, MailPayload, MailTemplate } from './mail.templates';

@Injectable()
export class MailService implements OnModuleInit, OnModuleDestroy {
  private readonly logger = new Logger(MailService.name);
  private transport?: Transporter;
  private timer?: ReturnType<typeof setInterval>;
  private running?: Promise<void>;
  constructor(private readonly prisma: PrismaService) {}

  onModuleInit() {
    if (process.env.MAIL_ENABLED !== 'true') {
      this.logger.warn(
        'MAIL_ENABLED is false: email remains queued; configure SMTP to deliver.',
      );
      return;
    }
    if (
      !process.env.SMTP_HOST ||
      !process.env.MAIL_FROM ||
      !process.env.PUBLIC_APP_URL
    ) {
      throw new Error(
        'MAIL_ENABLED requires SMTP_HOST, MAIL_FROM and PUBLIC_APP_URL.',
      );
    }
    const appUrl = new URL(process.env.PUBLIC_APP_URL);
    if (
      !['http:', 'https:'].includes(appUrl.protocol) ||
      appUrl.username ||
      appUrl.password ||
      (process.env.NODE_ENV === 'production' && appUrl.protocol !== 'https:')
    )
      throw new Error('Invalid PUBLIC_APP_URL');
    if (Boolean(process.env.SMTP_USER) !== Boolean(process.env.SMTP_PASSWORD))
      throw new Error('Configure both SMTP_USER and SMTP_PASSWORD.');
    const port = Number(process.env.SMTP_PORT || 587);
    if (!Number.isInteger(port) || port < 1 || port > 65535)
      throw new Error('Invalid SMTP_PORT');
    this.transport = createTransport({
      host: process.env.SMTP_HOST,
      port,
      secure: port === 465,
      requireTLS: true,
      auth: process.env.SMTP_USER
        ? { user: process.env.SMTP_USER, pass: process.env.SMTP_PASSWORD }
        : undefined,
      connectionTimeout: 10000,
      greetingTimeout: 10000,
      socketTimeout: 15000,
      disableFileAccess: true,
      disableUrlAccess: true,
    });
    this.timer = setInterval(() => {
      void this.flush();
    }, 5000);
    this.timer.unref();
    void this.flush();
  }

  async onModuleDestroy() {
    clearInterval(this.timer);
    await this.running;
    this.transport?.close();
  }

  async enqueue(
    recipient: string,
    template: MailTemplate,
    payload: MailPayload = {},
    db: Prisma.TransactionClient = this.prisma,
  ) {
    await db.$executeRaw`INSERT INTO email_outbox(recipient, template, payload)
      VALUES (${recipient}, ${template}, ${JSON.stringify(payload)}::jsonb)`;
  }

  flush(): Promise<void> {
    if (!this.transport) return Promise.resolve();
    if (this.running) return this.running;
    this.running = this.deliver()
      .catch(() => {
        this.logger.error('Email outbox unavailable; delivery will retry.');
      })
      .finally(() => {
        this.running = undefined;
      });
    return this.running;
  }

  private async deliver() {
    await this.prisma
      .$executeRaw`DELETE FROM auth_rate_limits WHERE expires_at < now()-interval '1 day'`;
    await this.prisma
      .$executeRaw`DELETE FROM account_email_tokens WHERE expires_at < now()-interval '7 days'`;
    await this.prisma
      .$executeRaw`DELETE FROM email_outbox WHERE status IN ('sent','failed') AND created_at < now()-interval '30 days'`;
    await this.prisma
      .$executeRaw`UPDATE email_outbox SET status='failed',payload='{}'::jsonb,last_error='LINK_EXPIRED'
      WHERE status='pending' AND template IN ('verify-email','reset-password')
        AND created_at + COALESCE((payload->>'minutes')::integer,0)*interval '1 minute' <= now()`;
    const rows = await this.prisma.$queryRaw<
      {
        id: string;
        recipient: string;
        template: MailTemplate;
        payload: MailPayload;
        attempts: number;
      }[]
    >`
      UPDATE email_outbox SET status = 'sending', attempts = attempts + 1, available_at = now() + interval '10 minutes'
      WHERE id IN (SELECT id FROM email_outbox WHERE status IN ('pending','sending') AND available_at <= now()
        ORDER BY available_at LIMIT 10 FOR UPDATE SKIP LOCKED)
      RETURNING id::text, recipient, template, payload, attempts`;
    for (const row of rows) {
      try {
        const result = await this.transport!.sendMail({
          from: process.env.MAIL_FROM,
          to: row.recipient,
          messageId: `<${row.id}@webgis.local>`,
          ...renderMail(row.template, row.payload),
        });
        if (!result.accepted?.length) throw new Error('SMTP_REJECTED');
        await this.prisma
          .$executeRaw`UPDATE email_outbox SET status='sent', sent_at=now(), payload='{}'::jsonb, last_error=NULL WHERE id=${row.id}::uuid`;
        this.logger.log(
          `Email delivered id=${row.id} template=${row.template}`,
        );
      } catch (error) {
        // Never log SMTP messages, recipient addresses, credentials or token URLs.
        const code =
          typeof error === 'object' &&
          error &&
          'code' in error &&
          /^[A-Z0-9_]{1,40}$/.test(String(error.code))
            ? String(error.code)
            : 'DELIVERY_FAILED';
        const failed = row.attempts >= 5;
        const delay = Math.min(3600, 30 * 2 ** row.attempts);
        await this.prisma
          .$executeRaw`UPDATE email_outbox SET status=${failed ? 'failed' : 'pending'}, last_error=${code},
          available_at=now()+${delay}*interval '1 second', payload=CASE WHEN ${failed} THEN '{}'::jsonb ELSE payload END WHERE id=${row.id}::uuid`;
        this.logger.warn(
          `Email delivery failed id=${row.id} attempt=${row.attempts} code=${code}`,
        );
      }
    }
  }
}
