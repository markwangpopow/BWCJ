"""Verify and restore the published BWCJ snapshot to an EMPTY target only."""
import argparse
import csv
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / 'sharing/manifest.json'


def verify(require_jedox=False):
    manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
    for entry in manifest['files']:
        path = ROOT / entry['path']
        if not path.exists() and entry.get('download_url') and not require_jedox:
            print('Native Jedox archive not downloaded; control snapshot verification continues.')
            continue
        if not path.is_file():
            raise ValueError('Missing: ' + entry['path'])
        with path.open('rb') as f:
            actual = hashlib.file_digest(f, 'sha256').hexdigest()
        if actual != entry['sha256'] or path.stat().st_size != entry['bytes']:
            raise ValueError('Checksum mismatch: ' + entry['path'])
        print('Verified:', entry['path'])
    with gzip.open(ROOT / 'sharing/backups/bwcj-control.json.gz', 'rt', encoding='utf-8') as f:
        dump = json.load(f)
    if dump['schema'] != 'bwcj' or dump['format'] != 1:
        raise ValueError('Unsupported snapshot')
    if {k: len(v['rows']) for k, v in dump['tables'].items()} != manifest['tables']:
        raise ValueError('Snapshot row count mismatch')
    return dump


def ident(name):
    if not re.fullmatch(r'[a-z_][a-z0-9_]*', name):
        raise ValueError('Invalid SQL identifier')
    return '"' + name + '"'


def restore_control(dump, sqlite_path=None, pg_env=None):
    pg = pg_env is not None
    destination = None
    if pg:
        import psycopg
        dsn = os.environ.get(pg_env)
        if not dsn:
            raise ValueError('Target connection environment variable is empty')
        c = psycopg.connect(dsn)
    else:
        destination = Path(sqlite_path).resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive file creation: never replace an existing database.
        with destination.open('xb'):
            pass
        c = sqlite3.connect(destination)
    try:
        if pg:
            # Serialize competing restores; refusal rolls back schema creation too.
            c.execute('SELECT pg_advisory_xact_lock(%s)', (0x4257434A,))
            if c.execute("SELECT 1 FROM information_schema.tables WHERE table_schema='bwcj' LIMIT 1").fetchone():
                raise ValueError('Target bwcj schema is not empty; restore refused')
            c.execute('CREATE SCHEMA IF NOT EXISTS bwcj')
            c.execute('SET LOCAL search_path=bwcj')
        else:
            c.execute('BEGIN')
        for name, table in dump['tables'].items():
            columns = []
            for column in table['columns']:
                dtype = column['data_type']
                if dtype not in ('text', 'integer'):
                    raise ValueError('Unexpected column type')
                definition = ident(column['column_name']) + ' ' + dtype
                default = column['column_default']
                if default is not None:
                    definition += ' DEFAULT ' + (default if pg else default.replace('::text', ''))
                if column['is_nullable'] == 'NO':
                    definition += ' NOT NULL'
                columns.append(definition)
            columns.extend(row['definition'] for row in table['constraints'])
            c.execute('CREATE TABLE ' + ident(name) + '(' + ','.join(columns) + ')')
        for name, table in dump['tables'].items():
            names = [col['column_name'] for col in table['columns']]
            marker = '%s' if pg else '?'
            statement = 'INSERT INTO ' + ident(name) + '(' + ','.join(map(ident, names)) + ') VALUES (' + ','.join([marker] * len(names)) + ')'
            records = [tuple(row.get(key) for key in names) for row in table['rows']]
            if pg:
                with c.cursor() as cursor:
                    cursor.executemany(statement, records)
            else:
                c.executemany(statement, records)
            for row in table['indexes']:
                statement = row['indexdef']
                if not pg:
                    statement = statement.replace('bwcj.', '').replace(' USING btree', '')
                c.execute(statement)
            count = c.execute('SELECT count(*) FROM ' + ident(name)).fetchone()[0]
            if count != len(records):
                raise ValueError('Restored row count mismatch')
        c.commit()
        print('Control restored:', len(dump['tables']), 'tables;', len(dump['tables']['versions']['rows']), 'versions')
    except Exception:
        c.rollback()
        c.close()
        if destination is not None:
            destination.unlink(missing_ok=True)  # This invocation created this file exclusively.
        raise
    finally:
        c.close()


def restore_jedox(server_path):
    import httpx
    url = os.environ.get('BWCJ_RESTORE_JEDOX_URL', '').rstrip('/')
    user = os.environ.get('BWCJ_RESTORE_JEDOX_USER', '')
    password = os.environ.get('BWCJ_RESTORE_JEDOX_PASSWORD', '')
    if not all([url, user, password]):
        raise ValueError('Set BWCJ_RESTORE_JEDOX_URL / USER / PASSWORD for the target environment')
    with httpx.Client(timeout=900) as client:
        def call(path, params):
            response = client.post(url + path, data=params)
            if response.status_code != 200:
                raise RuntimeError('Jedox ' + path + ' HTTP ' + str(response.status_code))
            return list(csv.reader(io.StringIO(response.text), delimiter=';'))
        sid = call('/server/login', {'user': user, 'extern_password': password})[0][0]
        try:
            databases = call('/server/databases', {'sid': sid})
            if any(len(row) > 1 and row[1] == 'BWCJ' for row in databases):
                raise ValueError('Target already has BWCJ; restore refused')
            # external_identifier is a path ON THE JEDOX SERVER, not this client.
            result = call('/database/create', {'sid': sid, 'new_name': 'BWCJ', 'type': 0, 'external_identifier': server_path})
            if not result or len(result[0]) < 2 or result[0][1] != 'BWCJ':
                raise RuntimeError('Unexpected restore response; inspect target server before retrying')
            print('Jedox BWCJ restored. Configure application and restore its control snapshot before startup.')
        finally:
            try:
                call('/server/logout', {'sid': sid})
            except Exception:
                pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--sqlite', help='Create a new SQLite control file; refuses an existing file')
    group.add_argument('--postgres-env', help='Name of an environment variable holding the EMPTY target PostgreSQL DSN')
    group.add_argument('--jedox-server-archive', help='Native ZIP path on the target Jedox server; refuses an existing BWCJ')
    parser.add_argument('--require-jedox', action='store_true', help='Also require and verify the native archive locally')
    args = parser.parse_args()
    dump = verify(require_jedox=args.require_jedox or bool(args.jedox_server_archive))
    if args.sqlite or args.postgres_env:
        restore_control(dump, args.sqlite, args.postgres_env)
    elif args.jedox_server_archive:
        restore_jedox(args.jedox_server_archive)
    else:
        print('Snapshot verification complete. No database was changed.')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        # Connection exceptions can contain credentials and addresses. Do not echo them.
        if isinstance(exc, (ValueError, FileExistsError)):
            print('Restore stopped:', str(exc), file=sys.stderr)
        else:
            print('Restore stopped:', type(exc).__name__, 'Check target connection, permissions and server logs.', file=sys.stderr)
        sys.exit(1)
