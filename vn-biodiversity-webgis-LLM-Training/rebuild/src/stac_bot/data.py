"""Read-only PostgreSQL inventory for the STAC_BOT rebuild."""
import os
import re
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

import psycopg

_PRIVATE = re.compile(r"(?:^|_)(?:user|users|password|passwd|secret|token|auth|session|email|phone|credential|permission|role|observer|created_by|updated_by)(?:_|$)", re.I)
_SCHEMA = re.compile(r"^[A-Za-z_][A-Za-z_0-9]*$")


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
        if _PRIVATE.search(table) or _PRIVATE.search(column):
            continue
        tables.setdefault(table, []).append({'name': column, 'type': dtype})
    return {'schema':schema, 'database_read_only':True, 'tables':tables,
            'note':'Inventory only; each table and field still requires explicit scientific admission.'}
