import stat
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.services import settings_store as store


class AtomicSettingsTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'config.env'
        self.path.write_text('PLEX_SERVER_TOKEN=old\n')
        self.path.chmod(0o644)

    def test_open_reader_keeps_old_file_and_new_file_is_private(self):
        with self.path.open() as reader:
            store._write_config({'plex_server_token': 'new'}, self.path)
            self.assertEqual(reader.read(), 'PLEX_SERVER_TOKEN=old\n')
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(store._parse_env_text(self.path.read_text())['PLEX_SERVER_TOKEN'], 'new')
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_failed_sync_or_replace_preserves_config_and_removes_staging_file(self):
        for operation in ('fsync', 'replace'):
            with self.subTest(operation=operation):
                with patch.object(store.os, operation, side_effect=OSError('unavailable')):
                    with self.assertRaises(OSError):
                        store._write_config({'plex_server_token': 'new'}, self.path)
                self.assertEqual(self.path.read_text(), 'PLEX_SERVER_TOKEN=old\n')
                self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_symlink_stays_connected_to_target(self):
        link = self.path.parent / 'linked.env'
        link.symlink_to(self.path.name)
        store._write_config({'plex_server_token': 'new'}, link)
        self.assertTrue(link.is_symlink())
        self.assertIn('PLEX_SERVER_TOKEN=new', self.path.read_text())
