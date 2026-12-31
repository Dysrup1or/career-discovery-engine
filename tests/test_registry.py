import io
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest

from discovery.registry import read_employers, open_registry, import_employers


HEADER = 'name,domain,industry,geography,careers_url,provider,region,board_token,source_url,channel,verified_at,access\n'


class RegistryCsvTest(unittest.TestCase):
    def test_valid_synthetic_row_normalizes_domain(self):
        row = 'Example,WWW.Example.INVALID.,Facilities,NYC,https://example.invalid/jobs,greenhouse,global,example,https://example.invalid,synthetic,,disabled\n'
        self.assertEqual(read_employers(io.StringIO(HEADER + row))[0]['domain'], 'example.invalid')

    def test_unknown_column_rejected(self):
        with self.assertRaises(ValueError):
            read_employers(io.StringIO(HEADER.rstrip() + ',extra\n'))

    def test_invalid_url_and_token_rejected(self):
        for url, token in [('http://example.invalid', 'valid'), ('https://example.invalid', '../bad')]:
            row = f'Example,example.invalid,Facilities,NYC,{url},greenhouse,global,{token},https://example.invalid,synthetic,,disabled\n'
            with self.subTest(url=url, token=token), self.assertRaises(ValueError):
                read_employers(io.StringIO(HEADER + row))

    def test_import_is_idempotent_and_persistent(self):
        row = 'Example,example.invalid,Facilities,NYC,https://example.invalid/jobs,greenhouse,global,example,https://example.invalid,synthetic,,disabled\n'
        records = read_employers(io.StringIO(HEADER + row))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'registry.sqlite'
            db = open_registry(path)
            self.assertEqual(import_employers(db, records), 1)
            self.assertEqual(import_employers(db, records), 0)
            db.close()
            db = open_registry(path)
            self.addCleanup(db.close)
            self.assertEqual(db.execute('select count(*) from registry_employers').fetchone()[0], 1)
            db.close()

    def test_newer_schema_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'registry.sqlite'
            with sqlite3.connect(path) as db:
                db.execute('pragma user_version=999')
            db.close()
            with self.assertRaises(ValueError):
                open_registry(path)

    def test_cli_import_and_replay(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'intake.csv'
            source.write_text(HEADER + 'Example,example.invalid,Facilities,NYC,https://example.invalid/jobs,greenhouse,global,example,https://example.invalid,synthetic,,disabled\n', encoding='utf-8')
            database = root / 'registry.sqlite'
            command = [sys.executable, '-m', 'discovery', '--db', str(database), 'import-employers', str(source)]
            first = subprocess.run(command, capture_output=True, text=True)
            second = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual((first.returncode, second.returncode), (0, 0), (first.stderr, second.stderr))
            self.assertIn('added: 1', first.stdout)
            self.assertIn('added: 0', second.stdout)

    def test_starter_database_migration_preserves_data_and_backup(self):
        from discovery.store import connect, register
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'starter.sqlite'
            db = connect(path)
            register(db, 'example.invalid', 'Example', '', '', '', 'demo:example')
            db.close()
            db = open_registry(path)
            self.assertEqual(db.execute('select count(*) from employers').fetchone()[0], 1)
            db.close()
            backup = sqlite3.connect(str(path) + '.pre-v1.bak')
            self.assertEqual(backup.execute('select count(*) from employers').fetchone()[0], 1)
            self.assertEqual(backup.execute('pragma user_version').fetchone()[0], 0)
            backup.close()
