import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from app import main
from app.services import tautulli_import as history


class IngestionTests(unittest.IsolatedAsyncioTestCase):
    async def history_page(self, payload):
        with patch.object(history.httpx, 'AsyncClient') as client:
            response = Mock()
            response.json.return_value = {'response': payload}
            client.return_value.__aenter__.return_value.get = AsyncMock(return_value=response)
            return await history.import_tautulli_api(Mock(), 'https://example.invalid', 'test', full=True)

    async def test_history_requires_success_and_complete_page(self):
        for payload in (
            {'result': 'error', 'message': 'Invalid apikey'},
            {'result': 'success'},
            {'result': 'success', 'data': {'data': [], 'recordsFiltered': 1}},
        ):
            with self.subTest(payload=payload):
                result = await self.history_page(payload)
                self.assertFalse(result.ok)
        empty = await self.history_page({'result': 'success', 'data': {
            'recordsTotal': 42, 'recordsFiltered': 0, 'data': [],
        }})
        self.assertTrue(empty.ok)

    async def test_failed_history_job_does_not_checkpoint(self):
        db = MagicMock()
        with (
            patch.object(main, 'SessionLocal') as factory,
            patch.object(main, 'set_app_setting') as save,
            patch.object(main, 'import_tautulli_api', return_value=history.TautulliImportResult()),
            patch.object(main, 'enrich_tautulli_bandwidth') as enrich,
        ):
            factory.return_value.__enter__.return_value = db
            with self.assertRaises(RuntimeError):
                await main.tautulli_initial_sync_job.__wrapped__('fingerprint', 'url', 'test')
            db.rollback.assert_called_once()
            enrich.assert_not_awaited()
            self.assertNotIn(main.TAUTULLI_BOOTSTRAP_FINGERPRINT_KEY, [c.args[1] for c in save.call_args_list])

    async def test_shared_rating_key_cannot_change_a_session(self):
        db = Mock()
        request = SimpleNamespace(headers={'x-mediaops-webhook-token': 'test'}, form=AsyncMock())
        metadata = {'ratingKey': '23'}
        with (
            patch.object(main.settings, 'plex_webhook_token', 'test'),
            patch.object(main, 'upsert_active_from_live') as upsert,
        ):
            for event in ('media.play', 'media.resume', 'media.pause', 'media.stop'):
                request.form.return_value = {'payload': json.dumps({'event': event, 'Metadata': metadata})}
                response = await main.plex_webhook(request, db)
                self.assertIn('ignored', json.loads(response.body))
            db.get.assert_not_called()
            upsert.assert_not_called()
            metadata['sessionKey'] = 45
            request.form.return_value = {'payload': json.dumps({'event': 'media.play', 'Metadata': metadata})}
            await main.plex_webhook(request, db)
            self.assertEqual(upsert.call_args.args[1]['session_key'], '45')
