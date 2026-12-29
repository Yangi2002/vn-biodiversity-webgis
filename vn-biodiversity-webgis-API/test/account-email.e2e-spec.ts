import 'reflect-metadata';
import { Test } from '@nestjs/testing';
import { INestApplication } from '@nestjs/common';
import { PrismaClient } from '@prisma/client';
import { PrismaPg } from '@prisma/adapter-pg';
import { Client } from 'pg';
import { randomUUID } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import request from 'supertest';
import { AuthModule } from '../src/auth/auth.module';
import { PrismaModule } from '../src/prisma/prisma.module';
import { PrismaService } from '../src/prisma/prisma.service';
import { MailService } from '../src/mail/mail.service';
import { AuthService } from '../src/auth/auth.service';
import { UserManagementModule } from '../src/user-management/user-management.module';
import { UserManagementService } from '../src/user-management/user-management.service';

// Explicitly opt in. The suite creates and drops only its own isolated schema.
const connectionString = process.env.EMAIL_E2E_DATABASE_URL;
(connectionString ? describe : describe.skip)(
  'Account email HTTP + PostgreSQL (isolated schema)',
  () => {
    const schema = `email_e2e_${randomUUID().replaceAll('-', '')}`;
    let client: Client;
    let prisma: PrismaClient;
    let app: INestApplication;
    let mail: MailService;
    let workerMail: MailService;
    const sent: { to: string; subject: string; text: string }[] = [];
    const smtp = jest.fn(
      async (message: { to: string; subject: string; text: string }) => {
        sent.push(message);
        return { accepted: [message.to] };
      },
    );
    const registration = (email = 'member@example.test') => ({
      displayName: 'Email Member',
      email,
      birthDate: '1990-01-01',
      gender: 'female',
      phone: '0901234567',
      password: 'Original-123',
      confirmPassword: 'Original-123',
      roles: ['administrator'],
    });
    const post = (path: string, body: object) =>
      request(app.getHttpServer()).post(`/auth/${path}`).send(body);
    const tokenIn = (message: { text: string }) =>
      message.text.match(/#token=([\w-]+)/)![1];
    const latest = (fragment: string) =>
      sent.filter((m) => m.subject.includes(fragment)).at(-1)!;
    async function flush() {
      await mail.flush();
    }

    beforeAll(async () => {
      process.env.MAIL_ENABLED = 'false';
      process.env.PUBLIC_APP_URL = 'https://webgis.example.test';
      process.env.AUTH_TOKEN_SECRET = 'email-e2e-secret-for-isolated-tests';
      client = new Client({ connectionString });
      await client.connect();
      if (!/^email_e2e_[a-f0-9]+$/.test(schema))
        throw new Error('Invalid test schema');
      await client.query(`CREATE SCHEMA "${schema}"`);
      await client.query(`SET search_path TO "${schema}"`);
      await client.query(`
      CREATE TABLE app_users(user_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),email text NOT NULL UNIQUE,
        display_name text,birth_date date,gender text,phone text,password_hash text NOT NULL,is_active boolean DEFAULT true,
        created_at timestamptz DEFAULT now(),updated_at timestamptz DEFAULT now());
      CREATE UNIQUE INDEX email_normalized ON app_users(lower(email));
      CREATE TABLE user_roles(user_id uuid REFERENCES app_users ON DELETE CASCADE,role_code text, PRIMARY KEY(user_id,role_code));
      CREATE TABLE governance_role_permissions(role_code text,permission_code text);
      INSERT INTO governance_role_permissions VALUES ('registered-user','species.view.published');
      CREATE TABLE auth_sessions(session_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),user_id uuid REFERENCES app_users ON DELETE CASCADE,
        refresh_token_hash text UNIQUE,expires_at timestamptz,revoked_at timestamptz,created_at timestamptz DEFAULT now(),last_used_at timestamptz DEFAULT now());
      INSERT INTO app_users(email,password_hash) VALUES ('legacy@example.test','legacy');
    `);
      await client.query(
        readFileSync(
          join(
            __dirname,
            '../prisma/migrations/202612300001_account_email/migration.sql',
          ),
          'utf8',
        ),
      );
      expect(
        (
          await client.query(
            "SELECT email_verified_at FROM app_users WHERE email='legacy@example.test'",
          )
        ).rows[0].email_verified_at,
      ).toBeTruthy();
      prisma = new PrismaClient({
        adapter: new PrismaPg({
          connectionString,
          options: `-c search_path=${schema}`,
        }),
      });
      const module = await Test.createTestingModule({
        imports: [PrismaModule, AuthModule, UserManagementModule],
      })
        .overrideProvider(PrismaService)
        .useValue(prisma)
        .compile();
      app = module.createNestApplication();
      app.useLogger(false);
      await app.init();
      mail = module.get(MailService);
      // No real SMTP connection or user email is used by these tests.
      (mail as unknown as { transport: unknown }).transport = {
        sendMail: smtp,
        close() {},
      };
      workerMail = mail;
    }, 30000);

    afterAll(async () => {
      await app?.close();
      await prisma?.$disconnect();
      if (client) {
        if (/^email_e2e_[a-f0-9]+$/.test(schema))
          await client.query(`DROP SCHEMA IF EXISTS "${schema}" CASCADE`);
        await client.end();
      }
    });

    beforeEach(async () => {
      sent.length = 0;
      smtp.mockClear();
      await client.query(
        'TRUNCATE email_outbox,account_email_tokens,auth_rate_limits,auth_sessions,user_roles,app_users CASCADE',
      );
    });

    it('registers only registered-user, requires verification, sends notifications, rejects reuse and allows login after verification', async () => {
      const result = await post('register', registration()).expect(201);
      expect(result.body.accessToken).toBeUndefined();
      expect(
        (await client.query('SELECT role_code FROM user_roles')).rows,
      ).toEqual([{ role_code: 'registered-user' }]);
      await post('login', {
        email: registration().email,
        password: registration().password,
      }).expect(401);
      await flush();
      const token = tokenIn(latest('Xác thực địa chỉ'));
      expect(
        (await client.query('SELECT token_hash FROM account_email_tokens'))
          .rows[0].token_hash,
      ).not.toEqual(token);
      await post('verify-email', { token }).expect(201);
      await post('verify-email', { token }).expect(400);
      await flush();
      expect(latest('Xác thực email thành công')).toBeDefined();
      await post('login', {
        email: registration().email,
        password: registration().password,
      }).expect(201);
    });

    it('resend invalidates the earlier link; expiration and wrong-purpose tokens are rejected', async () => {
      await post('register', registration()).expect(201);
      await flush();
      const previous = tokenIn(latest('Xác thực địa chỉ'));
      await post('resend-verification', { email: registration().email }).expect(
        201,
      );
      await flush();
      const current = tokenIn(latest('Xác thực địa chỉ'));
      expect(current).not.toBe(previous);
      await post('verify-email', { token: previous }).expect(400);
      await post('reset-password', {
        token: current,
        password: 'New-password123',
        confirmPassword: 'New-password123',
      }).expect(400);
      await client.query(
        "UPDATE account_email_tokens SET expires_at=now()-interval '1 second'",
      );
      await post('verify-email', { token: current }).expect(400);
    });

    it('uses identical responses and minimum response duration for known/unknown/disabled addresses and rate-limits both', async () => {
      const started = Date.now();
      const created = await post('register', registration()).expect(201);
      expect(Date.now() - started).toBeGreaterThanOrEqual(390);
      const duplicate = await post('register', registration()).expect(201);
      expect(duplicate.body).toEqual(created.body);
      const existing = await post('resend-verification', {
        email: registration().email,
      }).expect(201);
      const missing = await post('resend-verification', {
        email: 'missing@example.test',
      }).expect(201);
      expect(existing.body).toEqual(missing.body);
      await client.query('UPDATE app_users SET is_active=false');
      const disabled = await post('forgot-password', {
        email: registration().email,
      }).expect(201);
      const unknown = await post('forgot-password', {
        email: 'unknown@example.test',
      }).expect(201);
      expect(disabled.body).toEqual(unknown.body);
      await client.query('TRUNCATE auth_rate_limits');
      for (const email of [registration().email, 'missing@example.test']) {
        for (let n = 0; n < 5; n++)
          await post('forgot-password', { email }).expect(201);
        await post('forgot-password', { email }).expect(429);
      }
    }, 20000);

    async function verifiedAccount() {
      await post('register', registration()).expect(201);
      await flush();
      await post('verify-email', {
        token: tokenIn(latest('Xác thực địa chỉ')),
      }).expect(201);
      const login = await post('login', {
        email: registration().email,
        password: registration().password,
      }).expect(201);
      return login.body;
    }

    it('handles simultaneous duplicate registration without disclosing account existence', async () => {
      const results = await Promise.all([
        post('register', registration()),
        post('register', registration()),
      ]);
      expect(results.map((r) => r.status)).toEqual([201, 201]);
      expect(results[0].body).toEqual(results[1].body);
      expect(
        (await client.query('SELECT count(*)::integer AS count FROM app_users'))
          .rows[0].count,
      ).toBe(1);
    });

    it('limits by IP across different addresses and releases counters after the window expires', async () => {
      await post('forgot-password', { email: 'absent1@example.test' }).expect(
        201,
      );
      await client.query(
        "UPDATE auth_rate_limits SET hits=30 WHERE bucket LIKE 'request-email:ip:%'",
      );
      await post('forgot-password', { email: 'absent2@example.test' }).expect(
        429,
      );
      await client.query(
        "UPDATE auth_rate_limits SET expires_at=now()-interval '1 second'",
      );
      await post('forgot-password', { email: 'absent2@example.test' }).expect(
        201,
      );
    });

    it('a new reset request supersedes the previous reset link', async () => {
      await verifiedAccount();
      await post('forgot-password', { email: registration().email }).expect(
        201,
      );
      await flush();
      const previous = tokenIn(latest('Đặt lại mật khẩu'));
      await post('forgot-password', { email: registration().email }).expect(
        201,
      );
      await flush();
      const current = tokenIn(latest('Đặt lại mật khẩu'));
      await post('reset-password', {
        token: previous,
        password: 'New-password123',
        confirmPassword: 'New-password123',
      }).expect(400);
      await post('reset-password', {
        token: current,
        password: 'New-password123',
        confirmPassword: 'New-password123',
      }).expect(201);
    });

    it('resets once, revokes access and refresh sessions, notifies, and allows only the new password', async () => {
      const login = await verifiedAccount();
      await post('forgot-password', { email: registration().email }).expect(
        201,
      );
      await flush();
      const token = tokenIn(latest('Đặt lại mật khẩu'));
      const body = {
        token,
        password: 'New-password123',
        confirmPassword: 'New-password123',
      };
      const outcomes = await Promise.all([
        post('reset-password', body),
        post('reset-password', body),
      ]);
      expect(outcomes.map((r) => r.status).sort()).toEqual([201, 400]);
      await request(app.getHttpServer())
        .get('/auth/me')
        .set('Authorization', `Bearer ${login.accessToken}`)
        .expect(401);
      await post('refresh', { refreshToken: login.refreshToken }).expect(401);
      await post('login', {
        email: registration().email,
        password: registration().password,
      }).expect(401);
      await post('login', {
        email: registration().email,
        password: body.password,
      }).expect(201);
      await flush();
      expect(latest('Mật khẩu đã được thay đổi')).toBeDefined();
      expect(
        (
          await client.query(
            "SELECT payload FROM email_outbox WHERE status='sent'",
          )
        ).rows.every((r) => JSON.stringify(r.payload) === '{}'),
      ).toBe(true);
    });

    it('rejects expired reset tokens and malformed input, without changing passwords', async () => {
      await verifiedAccount();
      await post('forgot-password', { email: registration().email }).expect(
        201,
      );
      await flush();
      const token = tokenIn(latest('Đặt lại mật khẩu'));
      await client.query(
        "UPDATE account_email_tokens SET expires_at=now()-interval '1 second'",
      );
      await post('reset-password', {
        token,
        password: 'New-password123',
        confirmPassword: 'New-password123',
      }).expect(400);
      await post('reset-password', {
        token: '../../',
        password: 'New-password123',
        confirmPassword: 'New-password123',
      }).expect(400);
      await post('forgot-password', { email: {} }).expect(400);
      await post('login', {
        email: registration().email,
        password: registration().password,
      }).expect(201);
    });

    it('requires current password for profile changes and revokes the current session after password change', async () => {
      const login = await verifiedAccount();
      const body = {
        ...registration(),
        password: 'New-password123',
        confirmPassword: 'New-password123',
      };
      await request(app.getHttpServer())
        .put('/auth/profile')
        .set('Authorization', `Bearer ${login.accessToken}`)
        .send(body)
        .expect(400);
      await request(app.getHttpServer())
        .put('/auth/profile')
        .set('Authorization', `Bearer ${login.accessToken}`)
        .send({ ...body, currentPassword: registration().password })
        .expect(200);
      await post('refresh', { refreshToken: login.refreshToken }).expect(401);
      await flush();
      expect(latest('Mật khẩu đã được thay đổi')).toBeDefined();
    });

    it('keeps the original email until the new address is verified', async () => {
      const login = await verifiedAccount();
      await request(app.getHttpServer())
        .put('/auth/profile')
        .set('Authorization', `Bearer ${login.accessToken}`)
        .send({
          ...registration(),
          email: 'new@example.test',
          password: '',
          confirmPassword: '',
          currentPassword: registration().password,
        })
        .expect(200);
      expect(
        (await client.query('SELECT email FROM app_users')).rows[0].email,
      ).toBe(registration().email);
      await flush();
      expect(latest('Xác thực địa chỉ').to).toBe('new@example.test');
      await post('verify-email', {
        token: tokenIn(latest('Xác thực địa chỉ')),
      }).expect(201);
      expect(
        (await client.query('SELECT email FROM app_users')).rows[0].email,
      ).toBe('new@example.test');
      await post('refresh', { refreshToken: login.refreshToken }).expect(401);
    });

    it('commits account status with a notification and revokes disabled sessions', async () => {
      const login = await verifiedAccount();
      const service = app.get(UserManagementService);
      await service.updateStatus('test-admin', login.user.userId, false);
      await post('refresh', { refreshToken: login.refreshToken }).expect(401);
      await flush();
      expect(latest('Trạng thái tài khoản')).toBeDefined();
      const before = sent.length;
      await service.updateStatus('test-admin', login.user.userId, false);
      await flush();
      expect(sent.length).toBe(before);
      await service.updateStatus('test-admin', login.user.userId, true);
      await flush();
      expect(sent.length).toBe(before + 1);
    });

    it('retries SMTP errors and preserves the token without failing registration; records safe terminal failure', async () => {
      await post('register', registration()).expect(201);
      smtp.mockRejectedValueOnce(
        Object.assign(new Error('secret smtp details'), { code: 'ETIMEDOUT' }),
      );
      await workerMail.flush();
      let row = (await client.query('SELECT * FROM email_outbox')).rows[0];
      expect(row.status).toBe('pending');
      expect(row.attempts).toBe(1);
      expect(row.last_error).toBe('ETIMEDOUT');
      await client.query('UPDATE email_outbox SET available_at=now()');
      await flush();
      expect(
        (await client.query('SELECT status FROM email_outbox')).rows[0].status,
      ).toBe('sent');
      await post('resend-verification', { email: registration().email }).expect(
        201,
      );
      await client.query(
        "UPDATE email_outbox SET attempts=4 WHERE status='pending'",
      );
      smtp.mockRejectedValueOnce(new Error('private information'));
      await flush();
      row = (
        await client.query("SELECT * FROM email_outbox WHERE status='failed'")
      ).rows[0];
      expect(row.last_error).toBe('DELIVERY_FAILED');
      expect(row.payload).toEqual({});
    });
  },
);
