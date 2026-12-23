import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import main
from app.models import ActiveDownloadItem, PlexSession
from app.services import job_engine, plex_events


class OperationsTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
        self.addCleanup(engine.dispose)
        main.Base.metadata.create_all(engine)
        self.factory = sessionmaker(engine)
        self.enterContext(patch.object(main, 'SessionLocal', self.factory))
        self.client = TestClient(main.app)
        self.addCleanup(self.client.close)

    def test_metrics_access_and_labels(self):
        with patch.object(main.settings, 'metrics_token', ''):
            self.assertEqual(self.client.get('/metrics').status_code, 404)
        with patch.object(main.settings, 'metrics_token', 'private-token'):
            for auth in ('', 'Bearer wrong'):
                self.assertEqual(self.client.get('/metrics', headers={'Authorization': auth}).status_code, 401)
            with self.factory() as db:
                job_engine.record(db, 'plex-poll', dict(id='private-id', status='failed', error='sensitive',
                                  finished_at='2026-01-01T00:00:00', duration_seconds=1.5))
                job_engine.record(db, 'plex-poll', dict(id='new', status='running'))
                main.reconcile_download_queue(db, [dict(item_key='1', title='private-title', source='private-source')])
            response = self.client.get('/metrics', headers={'Authorization': 'Bearer private-token'})
            self.assertEqual(response.status_code, 200)
            self.assertIn('mediaops_queue_items 1.0', response.text)
            self.assertIn('mediaops_job_last_success{job_id="plex-poll"} 0.0', response.text)
            self.assertIn('mediaops_job_running{job_id="plex-poll"} 1.0', response.text)
            self.assertNotRegex(response.text, 'private-|sensitive')

    def test_readiness(self):
        with patch.object(main, 'scheduler') as scheduler:
            scheduler.running = False
            self.assertEqual(self.client.get('/readyz').status_code, 503)
            scheduler.running = True
            self.assertEqual(self.client.get('/readyz').status_code, 200)
            with patch.object(main, 'SessionLocal', side_effect=OperationalError(None, None, Exception())):
                self.assertEqual(self.client.get('/readyz').status_code, 503)
                self.assertEqual(self.client.get('/healthz').status_code, 200)

    def test_failed_source_preserves_age(self):
        with self.factory() as db:
            main.reconcile_download_queue(db, [dict(item_key=k, source=k) for k in ('a', 'b')])
            before = db.get(ActiveDownloadItem, 'a').last_seen_at
            self.assertEqual(main.reconcile_download_queue(db, [], {'a'}), (0, 1))
            self.assertEqual(db.get(ActiveDownloadItem, 'a').last_seen_at, before)

    def test_pause_and_poll_outage(self):
        start = datetime(2026, 1, 1)
        with self.factory() as db, patch.object(plex_events, 'datetime') as clock:
            for seconds, state in [(0, 'playing'), (30, 'paused'), (60, 'paused'), (90, 'playing'), (120, 'playing')]:
                clock.utcnow.return_value = start + timedelta(seconds=seconds)
                plex_events.upsert_active_from_live(db, dict(session_key='1', state=state, title='private'))
            with patch.object(main, 'current_user', return_value=True):
                self.assertEqual(self.client.get('/api/live-counts').json(), dict(playing=1, paused=0, downloads=0))
            clock.utcnow.return_value = start + timedelta(days=1)
            plex_events.reconcile_live_sessions(db, [])
            self.assertEqual(db.scalar(select(PlexSession)).watched_seconds, 60)
