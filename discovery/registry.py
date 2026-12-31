"""Validation for manual employer intake; no network access or database writes."""
import csv
import hashlib
import json
import re
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

FIELDS = ('name', 'domain', 'industry', 'geography', 'careers_url', 'provider',
          'region', 'board_token', 'source_url', 'channel', 'verified_at', 'access')
TOKEN = re.compile(r'[A-Za-z0-9_-]{1,100}\Z')
DOMAIN = re.compile(r'(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z')


def _url(value):
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError('invalid URL') from exc
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or port not in (None, 443):
        raise ValueError('expected an HTTPS URL without credentials or a nonstandard port')
    if not DOMAIN.fullmatch(parsed.hostname.lower().rstrip('.')):
        raise ValueError('invalid URL host')


def read_employers(stream):
    """Validate a complete CSV before the caller performs any writes."""
    reader = csv.DictReader(stream)
    if reader.fieldnames is None or len(reader.fieldnames) != len(FIELDS) or set(reader.fieldnames) != set(FIELDS):
        raise ValueError('unexpected CSV columns')
    result = []
    for row in reader:
        if None in row or any(value is None for value in row.values()):
            raise ValueError('invalid CSV row')
        row = {key: value.strip() for key, value in row.items()}
        domain = row['domain'].lower().rstrip('.')
        if domain.startswith('www.'):
            domain = domain[4:]
        if not row['name'] or not DOMAIN.fullmatch(domain):
            raise ValueError('invalid employer identity')
        row['domain'] = domain
        for key in ('careers_url', 'source_url'):
            if row[key]:
                _url(row[key])
        if row['board_token'] and not TOKEN.fullmatch(row['board_token']):
            raise ValueError('invalid board token')
        result.append(row)
    return result


def open_registry(path):
    """Open or migrate the local registry, retaining a pre-migration backup."""
    path = Path(path)
    existed = path.exists()
    db = sqlite3.connect(path)
    try:
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version > 1:
            raise ValueError('database schema is newer than this application')
        if version == 0:
            if existed:
                backup_path = path.with_name(path.name + '.pre-v1.bak')
                if backup_path.exists():
                    raise ValueError('migration backup already exists; preserve it and resolve manually')
                backup = sqlite3.connect(backup_path)
                try:
                    db.backup(backup)
                finally:
                    backup.close()
            with db:
                db.execute('CREATE TABLE registry_employers (fingerprint TEXT PRIMARY KEY, record_json TEXT NOT NULL)')
                db.execute('PRAGMA user_version=1')
        return db
    except BaseException:
        db.close()
        raise


def import_employers(db, records):
    """Persist validated intake rows, without resolving identity or enabling boards."""
    added = 0
    with db:
        for record in records:
            encoded = json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
            fingerprint = hashlib.sha256(encoded.encode('utf-8')).hexdigest()
            cursor = db.execute('INSERT OR IGNORE INTO registry_employers VALUES (?, ?)', (fingerprint, encoded))
            added += cursor.rowcount
    return added
