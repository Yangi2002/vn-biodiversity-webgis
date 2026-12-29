if (!process.env.EMAIL_E2E_DATABASE_URL) {
  throw new Error(
    'Set EMAIL_E2E_DATABASE_URL to a PostgreSQL test database with CREATE SCHEMA permission.',
  );
}
require('jest').run([
  '--config',
  'test/jest-e2e.json',
  '--runInBand',
  '--testPathPatterns=account-email',
]);
