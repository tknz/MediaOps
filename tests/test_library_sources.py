import unittest
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import main
from app.services import library_sources as sources, library_summary, library_audit, plex_events, metrics, plex_file_actions

LIBS = [
    dict(key='1', uuid='a', type='movie', title='Movies', paths=['/films', '/kids']),
    dict(key='2', uuid='b', type='movie', title='Movies (Streamed)', paths=['/media/streaming/movies']),
]
CFG = dict(plex_server_url='http://synthetic', plex_server_token='synthetic')


class SourceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread':False})
        self.addCleanup(engine.dispose)
        main.Base.metadata.create_all(engine)
        self.db = self.enterContext(Session(engine))
        sources.remember(self.db, LIBS)
        self.client = TestClient(main.app)
        self.addCleanup(self.client.close)
        self.enterContext(patch.dict(main.app.dependency_overrides, {main.get_db: lambda: self.db}))

    def test_paths_overrides_and_rename(self):
        rows = sources.sections(self.db)
        self.assertEqual(sources.storage_for('/kids/Streamed.mkv', rows), 'local')
        self.assertEqual(sources.storage_for('/kids2/a', rows), 'unknown')
        self.assertEqual(sources.storage_for('/media/streaming/movies/a', rows, rows[0]), 'streamed')
        library_audit.save(self.db, 'section-overrides', {'b': {'storage':'dvr'}})
        sources.remember(self.db, [dict(LIBS[1], title='Renamed')])
        self.assertEqual(sources.sections(self.db)[0]['storage'], 'dvr')

    def test_pages_and_access(self):
        for path in ['/settings/libraries','/libraries/sources']:
            self.assertEqual(self.client.get(path).status_code, 403)
        with patch.object(main,'current_user', return_value=SimpleNamespace(is_admin=True, username='admin')), patch.object(main,'all_settings',return_value=CFG), patch.object(main.PlexClient,'libraries',AsyncMock(return_value=LIBS)):
            self.assertIn('Movies (Streamed)', self.client.get('/settings/libraries').text)
            form = {'identity':['a','b'], **{s+':'+f:'' for s in ('a','b') for f in sources.FIELDS}}
            form['a:storage']='bad'
            self.assertEqual(self.client.post('/settings/libraries',data=form,headers={'Origin':'http://testserver'}).status_code,422)
            form['a:storage']='dvr'
            self.assertEqual(self.client.post('/settings/libraries',data=form,headers={'Origin':'http://testserver'},follow_redirects=False).status_code,303)
            self.assertEqual(sources.sections(self.db)[0]['storage'],'dvr')
            self.assertIn('Movies (Streamed)', self.client.get('/libraries/sources?storage=streamed').text)

    def test_history_and_metrics(self):
        active = plex_events.upsert_active_from_live(self.db, dict(session_key='1',library_key='2',type='movie',title='Fixture'))
        self.assertIn(b'mediaops_sessions_by_storage{storage="streamed"} 1.0',metrics.snapshot(self.db,True))
        row = plex_events.finalize_session(self.db,active)
        self.assertEqual((row.library_key,row.library_uuid,row.library,row.storage),('2','b','Movies (Streamed)','streamed'))
        with patch.object(main,'current_user',return_value=SimpleNamespace(is_admin=True,username='admin')):
            self.assertIn('Fixture',self.client.get('/history?storage=streamed&section=2').text)
            self.assertNotIn('Fixture',self.client.get('/history?storage=local').text)
            self.assertIn('Fixture',self.client.get('/libraries/sources').text)

    async def test_partial_inventory_and_protection(self):
        library_audit.save(self.db,'inventory-summary',dict(provider='Plex',complete=True,total_bytes=9000))
        client=AsyncMock()
        client.libraries.return_value=LIBS
        def page(path, **kw):
            root='/films' if '/1/' in path else '/media/streaming/movies'
            return f'<MediaContainer><Video guid="plex://movie/1"><Media><Part file="{root}/a" size="10"/><Part file="{root}/b"/></Media></Video></MediaContainer>'
        client.get.side_effect=page
        with patch.object(library_summary,'PlexClient',return_value=client):
            inv=await library_summary.summary(self.db,CFG,refresh=True)
        self.assertTrue(inv['sizes_only'])
        self.assertEqual((inv['total_bytes'],inv['streamed_bytes'],inv['shared_movies']),(10,10,1))
        files=library_audit.state(self.db,'plex-file-catalogue')['files']
        self.assertEqual([f['path'] for f in sources.local_files(self.db,files)],['/films/a'])
        with patch.object(plex_file_actions,'selected',return_value=files[-1]):
            with self.assertRaisesRegex(ValueError,'Streamed'):
                await plex_file_actions.inspect(self.db,'1',plex=client)
