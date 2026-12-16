"""HTTP security, persistent decisions, migration, and range regression tests."""
import concurrent.futures
import contextlib
import io
import http.client
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python'))
import settings
from catalog import build
from catalog.favorites import FavoriteStore, cue_index, summary
from catalog.server import make_server, MAX_BODY, tailscale, serve


def fixture():
    return {'generated':'2026-12-17', 'projects':[], 'profiles':[{'name':'reasynth','label':'ReaSynth','default':True}],
            'batches':[{'id':'test', 'title':'テスト', 'agent':'作者', 'created':'2026-12-15', 'categories':[],
                        'cues':[{'key':'test/a','batch':'test','id':'a','title':'曲A','category':'talk','mood':'穏やか',
                                 'bpm':100,'meter':'4/4','duration':1,'loop':True,'path':'a.wav','src':'/media/library/test/a.wav',
                                 'has_score':True,'parts':[{'role':'lead','voices':['pulse']}]}]}]}


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.library=self.root/'library'; self.projects=self.root/'projects'; self.lists=self.root/'lists'
        for p in (self.library/'test', self.projects, self.lists):p.mkdir(parents=True)
        (self.library/'test/a.wav').write_bytes(b'0123456789')
        (self.library/'test/compose.py').write_text('private',encoding='utf-8')
        self.store=FavoriteStore(self.root/'reviews',self.lists)
        self.content=fixture()
        self.patches=[patch.object(settings,'LIBRARY',self.library),patch.object(settings,'PROJECTS',self.projects)]
        for p in self.patches:p.start()
        self.server=make_server(0,self.store,lambda:self.content)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.port=self.server.server_port

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join()
        for p in self.patches:p.stop()
        self.tmp.cleanup()

    def request(self,path='/',body=None,headers=None,method=None):
        conn=http.client.HTTPConnection('127.0.0.1',self.port,timeout=5)
        h={'Origin':f'http://127.0.0.1:{self.port}', 'Content-Type':'application/json'}
        h.update(headers or {})
        conn.request(method or ('POST' if body is not None else 'GET'),path,json.dumps(body).encode() if body is not None else None,h)
        response=conn.getresponse();result=response.status,dict(response.getheaders()),response.read();conn.close();return result

    def test_star_survives_restart_and_exports(self):
        status,_,body=self.request('/api/favorite',{'key':'test/a','on':True})
        self.assertEqual((status,json.loads(body)['favorites']),(200,['test/a']))
        self.assertEqual(FavoriteStore(self.root/'reviews',self.lists).read(cue_index(self.content)),['test/a'])
        self.assertEqual(self.request('/api/project-list',{'profiles':['reasynth'],'batch':'other'})[0],400)
        self.assertEqual(self.request('/api/project-list',{'profiles':['reasynth'],'batch':None})[0],200)
        saved=json.loads((self.lists/'latest.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['format'],'music-project-list/1');self.assertEqual(saved['items'][0]['key'],'test/a')
        self.assertEqual(json.loads(self.request('/api/favorite',{'key':'test/a','on':False})[2])['favorites'],[])

    def test_invalid_values(self):
        for body in [{'key':'missing','on':True},{'key':'test/a'},{'key':'test/a','on':1},{'key':1,'on':True},{'key':'test/a','on':True,'x':1},[]]:
            self.assertEqual(self.request('/api/favorite',body)[0],400,body)
        self.assertEqual(self.request('/api/favorite',{'key':'x'*MAX_BODY,'on':True})[0],413)

    def test_seed_from_latest_list_once(self):
        (self.lists/'latest.json').write_text(json.dumps({'items':['test/a']}),encoding='utf-8')
        index=cue_index(self.content);self.assertEqual(self.store.read(index),['test/a'])
        self.store.set({'key':'test/a','on':False},index);self.assertEqual(self.store.read(index),[])

    def test_concurrent_stars(self):
        base=self.content['batches'][0]['cues'][0]
        self.content['batches'][0]['cues']=[{**base,'key':f'test/{i}','id':str(i)} for i in range(20)]
        index=cue_index(self.content)
        with concurrent.futures.ThreadPoolExecutor() as pool:
            list(pool.map(lambda k:self.store.set({'key':k,'on':True},index),index))
        self.assertEqual(sorted(self.store.read(index)),sorted(index))
        self.assertEqual(summary(self.content,self.store)['trends']['作者'],[{'name':'作者','starred':20,'total':20}])

    def test_origin_host(self):
        body={'key':'test/a','on':True}
        for headers in [{'Origin':'https://evil.example'}, {'Origin':'null'}, {'Host':'evil.example'},
                        {'Origin':'http://localhost:'+str(self.port)}]:
            self.assertEqual(self.request('/api/favorite',body,headers)[0],403)
        self.assertEqual(self.request('/',headers={'Host':'evil.example'})[0],403)
        self.assertEqual(self.request('/api/favorite',body,{'Content-Type':'text/plain'})[0],415)

    def test_ranges(self):
        for value,expected,body in [('bytes=2-5',206,b'2345'),('bytes=7-',206,b'789'),('bytes=-3',206,b'789'),
                                    ('bytes=0-99',206,b'0123456789'),('bytes=10-',416,b''),('bytes=-0',416,b''),
                                    ('bytes=5-2',416,b''),('bytes=0-1,4-5',416,b'')]:
            status,headers,actual=self.request('/media/library/test/a.wav',headers={'Range':value})
            self.assertEqual((status,actual),(expected,body),value)
            self.assertIn('Content-Range',headers)
        self.assertEqual(self.request('/media/library/test/a.wav',method='HEAD')[2],b'')

    def test_source_traversal(self):
        for path in ['/media/library/test/compose.py','/media/library/../outside.wav',
                     '/media/library/%2e%2e/outside.wav','/media/library/test%5c..%5coutside.wav',
                     '/media/library/C:/outside.wav','/media/projects/no.rpp']:
            self.assertEqual(self.request(path)[0],404,path)
        outside=self.root/'outside.wav';outside.write_bytes(b'secret')
        try:(self.library/'test/link.wav').symlink_to(outside)
        except OSError:pass
        else:self.assertEqual(self.request('/media/library/test/link.wav')[0],404)

    def test_fresh_catalog(self):
        self.assertIn('曲A',self.request()[2].decode())
        self.content['batches'][0]['cues'][0]['title']='新しい曲'
        html=self.request()[2].decode();self.assertIn('新しい曲',html);self.assertIn('"favorites": []',html)

    def test_remote_occupied(self):
        with patch('catalog.server.shutil.which',return_value='tailscale'),patch('catalog.server.subprocess.check_output',side_effect=[
            json.dumps({'BackendState':'Running','Self':{'DNSName':'host.tail.example.'}}),json.dumps({'TCP':{'8445':{'HTTPS':True}}})]):
            with self.assertRaisesRegex(RuntimeError,'8445'):tailscale()

    def test_remote_preserves_other_ports(self):
        with patch('catalog.server.shutil.which',return_value='tailscale'),patch('catalog.server.subprocess.check_output',side_effect=[
            json.dumps({'BackendState':'Running','Self':{'DNSName':'host.tail.example.'}}),json.dumps({'TCP':{'443':{'HTTPS':True}}})]):
            self.assertEqual(tailscale(),('tailscale','host.tail.example'))

    def test_remote_shutdown_even_if_off_fails(self):
        fake_server = MagicMock(server_port=12345)
        fake_thread = MagicMock()
        fake_thread.is_alive.return_value = True
        fake_thread.join.side_effect = [KeyboardInterrupt, None]
        child = MagicMock()
        child.poll.return_value = None
        with patch('catalog.server.tailscale',return_value=('tailscale','host.tail.example')), \
             patch('catalog.server.make_server',return_value=fake_server), \
             patch('catalog.server.threading.Thread',return_value=fake_thread), \
             patch('catalog.server.subprocess.Popen',return_value=child) as launch, \
             patch('catalog.server.subprocess.run',side_effect=TimeoutError) as off:
            with self.assertRaises(TimeoutError), contextlib.redirect_stdout(io.StringIO()):serve(12345,True)
        self.assertNotIn('--bg',launch.call_args.args[0])
        off.assert_called_once_with(['tailscale','serve','--https=8445','off'],timeout=15,check=False)
        child.terminate.assert_called_once()
        fake_server.shutdown.assert_called_once()
        fake_server.server_close.assert_called_once()


if __name__=='__main__':unittest.main()
