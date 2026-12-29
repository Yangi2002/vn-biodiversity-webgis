from stac_bot.data import settings, load_db_env, safe_source_url


def test_prisma_schema_removed_and_unrelated_options_preserved(monkeypatch):
    monkeypatch.setenv('DATABASE_URL', 'postgresql://example:example@localhost/db?schema=biology&sslmode=require')
    monkeypatch.delenv('BIODIVERSITY_DATABASE_URL', raising=False)
    monkeypatch.delenv('BIODIVERSITY_DATABASE_SCHEMA', raising=False)
    dsn, schema = settings()
    assert schema == 'biology' and 'schema=' not in dsn and 'sslmode=require' in dsn


def test_env_loader_does_not_copy_unrelated_secrets(tmp_path,monkeypatch):
    path=tmp_path/'.env'
    path.write_text('DATABASE_URL="postgresql://host/db?schema=public"\nAPI_SECRET=hidden\n',encoding='utf-8')
    monkeypatch.delenv('API_SECRET',raising=False)
    load_db_env(path)
    assert settings()[1]=='public'
    import os
    assert 'API_SECRET' not in os.environ


def test_source_urls_never_expose_userinfo_or_tokens():
    url=safe_source_url('https://user:password@example.org/source?id=10&api_key=secret&token=abc')
    assert url=='https://example.org/source?id=10'
    assert safe_source_url('file:///etc/passwd') is None
def test_malformed_source_url_is_rejected():
    from stac_bot.data import safe_source_url
    assert safe_source_url('http://[bad') is None
