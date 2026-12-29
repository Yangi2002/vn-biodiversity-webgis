from stac_bot.data import settings


def test_prisma_schema_removed_and_unrelated_options_preserved(monkeypatch):
    monkeypatch.setenv('DATABASE_URL', 'postgresql://example:example@localhost/db?schema=biology&sslmode=require')
    monkeypatch.delenv('BIODIVERSITY_DATABASE_URL', raising=False)
    monkeypatch.delenv('BIODIVERSITY_DATABASE_SCHEMA', raising=False)
    dsn, schema = settings()
    assert schema == 'biology' and 'schema=' not in dsn and 'sslmode=require' in dsn
