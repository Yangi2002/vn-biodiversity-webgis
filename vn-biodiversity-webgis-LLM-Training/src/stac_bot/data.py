"""Read-only PostgreSQL inventory for the STAC_BOT rebuild."""
import os
import re
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

import psycopg

_PRIVATE = re.compile(r"(?:^|_)(?:users?|username|passwords?|passwd|secrets?|tokens?|api_key|auth|sessions?|emails?|phones?|credentials?|permissions?|roles?|governance|observers?|created_by|updated_by)(?:_|$)", re.I)
_SCHEMA = re.compile(r"^[A-Za-z_][A-Za-z_0-9]*$")


def load_db_env(path):
    """Read only PostgreSQL settings from a local .env, never log their values."""
    allowed = {'DATABASE_URL','BIODIVERSITY_DATABASE_URL','BIODIVERSITY_DATABASE_SCHEMA',
               'GBIF_API_URL','INATURALIST_API_URL','CROSSREF_API_URL','EUROPEPMC_API_URL',
               'IUCN_API_URL','IUCN_API_TOKEN','STAC_INTERNAL_KEY','STAC_EXPECTED_CHECKPOINT_SHA256',
               'STAC_API_FALLBACK_SOURCES','STAC_PROVINCES_FILE'}
    from pathlib import Path
    for line in Path(path).read_text(encoding='utf-8-sig').splitlines():
        line=line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key,value=line.split('=',1)
        key=key.strip()
        if key not in allowed:
            continue
        value=value.strip()
        if len(value)>=2 and value[0]==value[-1] and value[0] in ('"',"'"):
            value=value[1:-1]
        os.environ[key]=value


def safe_source_url(value):
    """Strip userinfo and sensitive query parameters from source provenance."""
    if not isinstance(value,str) or not value.strip():return None
    try:
        parts=urlsplit(value.strip())
        host=parts.hostname
    except ValueError:
        return None
    if parts.scheme not in {'https','http'} or not host:return None
    if ':' in host:host='['+host+']'
    try:port=parts.port
    except ValueError:return None
    if port:host+=':'+str(port)
    query=urlencode([(k,v) for k,v in parse_qsl(parts.query,keep_blank_values=True)
                     if not _PRIVATE.search(k) and not re.search(r'(?:token|secret|password|api.?key|authorization)',k,re.I)])
    return urlunsplit((parts.scheme,host,parts.path,query,''))


def settings():
    url = os.getenv('BIODIVERSITY_DATABASE_URL') or os.getenv('DATABASE_URL')
    if not url:
        raise ValueError('DATABASE_URL or BIODIVERSITY_DATABASE_URL is required')
    parts = urlsplit(url)
    query = parse_qsl(parts.query, keep_blank_values=True)
    schema = os.getenv('BIODIVERSITY_DATABASE_SCHEMA') or next((v for k,v in query if k == 'schema'), 'public')
    if not _SCHEMA.fullmatch(schema):
        raise ValueError('Invalid PostgreSQL schema')
    dsn = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode([(k,v) for k,v in query if k != 'schema']), parts.fragment))
    return dsn, schema


def inventory():
    """Return names and types only, no data, credentials or API calls."""
    dsn, schema = settings()
    with psycopg.connect(dsn, connect_timeout=7, options='-c default_transaction_read_only=on') as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        rows = conn.execute('SELECT table_name, column_name, data_type FROM information_schema.columns WHERE table_schema=%s ORDER BY table_name, ordinal_position', (schema,)).fetchall()
    tables = {}
    for table, column, dtype in rows:
        if table.startswith('_') or table in {'spatial_ref_sys','geometry_columns','geography_columns'} or _PRIVATE.search(table) or _PRIVATE.search(column) or column in {'embedding','image_data'}:
            continue
        tables.setdefault(table, []).append({'name': column, 'type': dtype})
    return {'schema':schema, 'database_read_only':True, 'tables':tables,
            'note':'Inventory only; each table and field still requires explicit scientific admission.'}
