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

    async def test_missing_size_requires_confirmed_missing_part(self):
        from xml.etree import ElementTree as ET
        node = ET.fromstring('<Video ratingKey="45"><Media><Part id="1" file="/old"/><Part id="2" file="/new" size="50"/></Media></Video>')
        parts = node.findall('./Media/Part')
        client = AsyncMock()
        client.get.return_value = '<MediaContainer><Video ratingKey="45"><Media><Part id="1" file="/old" exists="0"/></Media></Video></MediaContainer>'
        self.assertEqual(await library_summary.available_parts(client,node,parts), [parts[1]])
        client.get.assert_awaited_once_with('/library/metadata/45',checkFiles=1)
        client.get.return_value = client.get.return_value.replace('/old','/different')
        self.assertEqual(await library_summary.available_parts(client,node,parts), parts)
        client.get.side_effect = TimeoutError()
        self.assertEqual(await library_summary.available_parts(client,node,parts), parts)

    def test_backfill_only_unique_keys_and_keep_existing(self):
        index = {}
        a,b = sources.sections(self.db)
        for key, section in [('1',a), ('2',a), ('2',b), ('3',b)]:
            sources.remember_item(index, dict(ratingKey=key,type='movie'),section,section['storage'])
        for key, kind, section in [('1','movie',None),('2','movie',None),('3','movie','1'),('3','clip',None)]:
            active = plex_events.upsert_active_from_live(self.db,dict(session_key=kind+key,rating_key=key,type=kind,library_key=section))
            plex_events.finalize_session(self.db,active)
        self.assertEqual(sources.fill_history(self.db,index),1)
        self.assertEqual(sources.fill_history(self.db,index),0)
        self.assertEqual([r.library for r in self.db.query(main.PlexSession).order_by(main.PlexSession.id)],['Movies',None,'Movies',None])

    def test_overview_labels_and_size_only_warning(self):
        from datetime import datetime
        active = plex_events.upsert_active_from_live(self.db, dict(session_key='test', library_key='2', type='movie', title='Fixture'))
        row = plex_events.finalize_session(self.db, active)
        row.thumb_path = '/library/metadata/1/thumb'
        library_audit.save(self.db, 'inventory-summary', dict(schema_version=library_summary.SCHEMA_VERSION,
            complete=False, sizes_only=True, checked_at=datetime.utcnow().isoformat(), sources=[],
            errors=[dict(source='TV', error='Missing file size')]))
        with patch.object(main,'current_user',return_value=SimpleNamespace(is_admin=True,username='admin')), patch.object(main,'ensure_art_cached',AsyncMock(return_value='thumb')):
            html = self.client.get('/admin').text
            self.assertIn('class="played-library">Movies (Streamed)', html)
            self.assertNotIn('Partial inventory',html)
            self.assertNotIn('Missing file size',html)
