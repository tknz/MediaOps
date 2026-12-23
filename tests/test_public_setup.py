"""Regression coverage for initial setup and upgrades from legacy setup mode."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient

from app import main


class PublicSetupTests(unittest.IsolatedAsyncioTestCase):
    def test_legacy_setup_flag_does_not_create_an_admin(self):
        db = Mock()
        with patch.object(main, 'settings', SimpleNamespace(setup_no_auth=True)), \
             patch.object(main, 'configured', return_value=False):
            self.assertIsNone(main.current_user(SimpleNamespace(session={}), db))
        db.scalar.assert_not_called()
        db.add.assert_not_called()

    def test_local_only_setup_requires_login_for_all_service_writes(self):
        client = TestClient(main.app)
        values = {'local_auth_username': 'admin', 'local_auth_password_hash': 'configured'}
        with patch.object(main, 'configured', return_value=False), \
             patch.object(main, 'all_settings', return_value=values), \
             patch.object(main, 'setup_token_valid', return_value=True), \
             patch.object(main, 'set_settings') as save:
            self.assertEqual(client.get('/setup', follow_redirects=False).headers['location'], '/')
            for path in ('/setup', '/settings/test-service', '/settings/test-homeassistant-webhook',
                         '/settings/import-tautulli', '/settings/enrich-tautulli-bandwidth'):
                with self.subTest(path=path):
                    response = client.post(path, headers={'Origin': 'http://testserver'}, follow_redirects=False)
                    self.assertEqual(response.status_code, 403)
            save.assert_not_called()

    async def test_login_without_owner_cannot_claim_administration(self):
        request = SimpleNamespace(session={'auth_flow': 'login'})
        db = Mock()
        db.scalar.return_value = None
        with patch.object(main, 'configured', return_value=True), \
             patch.object(main, 'all_settings', return_value={'plex_server_token': 'configured'}), \
             patch.object(main, 'fetch_identity', AsyncMock(return_value={'id': '7', 'username': 'viewer'})), \
             patch.object(main, 'set_settings') as save:
            result = await main._finish_plex_auth(request, db, 'fixture')
            self.assertEqual(result['status'], 'signed_in')
            self.assertFalse(db.add.call_args.args[0].is_admin)
            save.assert_not_called()

    async def test_setup_callback_rechecks_existing_local_owner(self):
        db = Mock()
        request = SimpleNamespace(session={'auth_flow': 'setup'})
        values = {'local_auth_username': 'admin', 'local_auth_password_hash': 'configured'}
        with patch.object(main, 'configured', return_value=False), \
             patch.object(main, 'all_settings', return_value=values), \
             patch.object(main, 'fetch_identity', AsyncMock(return_value={'id': '7'})):
            result = await main._finish_plex_auth(request, db, 'fixture')
            self.assertEqual(result['status'], 'expired')
            db.add.assert_not_called()

    async def test_initial_setup_can_select_only_an_owned_server(self):
        db = Mock()
        db.scalar.return_value = None
        request = SimpleNamespace(session={'auth_flow': 'setup'})
        servers = [{'clientIdentifier': 'home', 'name': 'Home', 'owned': True}]
        with patch.object(main, 'configured', return_value=False), \
             patch.object(main, 'all_settings', return_value={}), \
             patch.object(main, 'fetch_identity', AsyncMock(return_value={'id': '7'})), \
             patch.object(main, 'fetch_resources', AsyncMock(return_value=[])), \
             patch.object(main, '_compact_plex_servers', return_value=servers), \
             patch.object(main, 'refresh_plex_accounts', AsyncMock()), \
             patch.dict(main.PENDING_PLEX_AUTHS, {}, clear=True), \
             patch.object(main, 'set_settings') as save:
            result = await main._finish_plex_auth(request, db, 'fixture')
            self.assertEqual(result['status'], 'server_select')
            db.scalar.return_value = db.add.call_args.args[0]
            self.assertTrue(db.scalar.return_value.is_admin)
            save.assert_called_once_with({'plex_owner_id': '7'})
            denied = await main.setup_plex_server_post(request, db, 'other', 'https://media.example.org', '')
            self.assertEqual(denied.status_code, 403)
            ok = await main.setup_plex_server_post(request, db, 'home', 'https://media.example.org', '')
            self.assertEqual(ok.headers['location'], '/setup/services')
            self.assertEqual(save.call_args.args[0]['plex_machine_id'], 'home')
            self.assertFalse(main.PENDING_PLEX_AUTHS)
