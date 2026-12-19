import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from xiaohongshu.database import Database
from xiaohongshu.viewer import make_server
from xiaohongshu.jobs import Jobs, JobControl
from xiaohongshu import perf
from test_database import report


class ViewerTests(unittest.TestCase):
    def test_control_requires_token_origin_and_specific_job(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'db.sqlite3'
            jobs = Jobs(path)
            job = jobs.create('check', {}, preflight=False)
            JobControl(jobs, job['id'])
            server = make_server(path, 0, jobs)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f'http://127.0.0.1:{server.server_port}'
                with urlopen(url + '/api/control-session') as r:
                    token = json.load(r)['token']
                def command(headers, jid=job['id']):
                    return urlopen(Request(url + '/api/jobs/pause', data=json.dumps({'job_id':jid}).encode(),
                                           headers={'Content-Type':'application/json', **headers}, method='POST'))
                with self.assertRaises(HTTPError) as cm:
                    command({})
                self.assertEqual(cm.exception.code, 403)
                with self.assertRaises(HTTPError) as cm:
                    command({'X-Control-Token':token, 'Origin':'https://other.example'})
                self.assertEqual(cm.exception.code, 403)
                with self.assertRaises(HTTPError) as cm:
                    command({'X-Control-Token':token}, 'wrong-id')
                self.assertEqual(cm.exception.code, 404)
                with command({'X-Control-Token':token, 'Origin':url}) as r:
                    self.assertEqual(r.status, 202)
                    self.assertEqual(json.load(r)['job']['status'], 'pausing')
                self.assertEqual(jobs.get(job['id'])['desired'], 'pause')
            finally:
                server.shutdown()
                server.server_close()
                thread.join(3)

    def test_queries_endpoint_updates_running_job_queue(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'db.sqlite3'
            jobs = Jobs(path)
            job = jobs.create('research', {'query':'电烙铁 推荐','continuous':True,
                                           'queries':['电烙铁 推荐','电烙铁 鼠标维修 型号 推荐']}, preflight=False)
            JobControl(jobs, job['id'])
            server = make_server(path, 0, jobs)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f'http://127.0.0.1:{server.server_port}'
                with urlopen(url + '/api/control-session') as r:
                    token = json.load(r)['token']
                def post(queries, jid=job['id']):
                    return urlopen(Request(url + '/api/jobs/queries',
                                           data=json.dumps({'job_id':jid,'queries':queries}).encode(),
                                           headers={'Content-Type':'application/json','X-Control-Token':token,
                                                    'Origin':url}, method='POST'))
                with post(['电烙铁 推荐', '电烙铁 200元 推荐']) as r:
                    self.assertEqual(r.status, 202)
                    self.assertEqual(json.load(r)['job']['params']['queries'], ['电烙铁 推荐', '电烙铁 200元 推荐'])
                self.assertEqual(jobs.get(job['id'])['params']['queries'], ['电烙铁 推荐', '电烙铁 200元 推荐'])
                with self.assertRaises(HTTPError) as cm:
                    post([])
                self.assertEqual(cm.exception.code, 400)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(3)

    def test_read_only_api_and_relationships(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'db.sqlite3'
            Database(path).save(report())
            server = make_server(path, 0)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                url = f'http://127.0.0.1:{server.server_port}'
                with urlopen(url + '/api/notes/n1') as response:
                    data = json.load(response)
                    self.assertIn("default-src 'self'", response.headers['Content-Security-Policy'])
                    self.assertEqual(data['comments'][2]['parent_id'], 'b')
                    self.assertEqual(len(data['observations']), 3)
                with urlopen(url + '/') as response:
                    self.assertIn('调研控制台', response.read().decode('utf-8'))
                with self.assertRaises(HTTPError) as cm:
                    urlopen(Request(url + '/api/notes/n1', data=b'{}', method='POST'))
                self.assertEqual(cm.exception.code, 404)
                with self.assertRaises(HTTPError) as cm:
                    urlopen(url + '/data/xiaohongshu.sqlite3')
                self.assertEqual(cm.exception.code, 404)
            finally:
                server.shutdown()
                server.server_close()
                worker.join(timeout=3)

    def test_timings_window_and_self_exclusion(self):
        perf.reset()  # 窗口是进程级全局，先清掉其它测试留下的样本。
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'db.sqlite3'
            Database(path).save(report())
            server = make_server(path, 0)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                url = f'http://127.0.0.1:{server.server_port}'
                urlopen(url + '/api/notes/n1').read()
                urlopen(url + '/api/summary').read()
                try:
                    urlopen(url + '/api/notes/missing').read()  # 404 也应计入错误数
                except HTTPError:
                    pass
                with urlopen(url + '/api/timings') as response:
                    snap = json.load(response)
                self.assertGreaterEqual(snap['window'], 10)
                endpoints = snap['endpoints']
                self.assertIn('/api/notes/:id', endpoints)
                self.assertIn('/api/summary', endpoints)
                self.assertNotIn('/api/timings', endpoints)
                note = endpoints['/api/notes/:id']
                self.assertEqual(note['count'], 2)
                self.assertEqual(note['errors'], 1)
                for step in ('db_connect', 'note_row', 'comments', 'observations'):
                    self.assertIn(step, note['steps'])
                self.assertIn('query', endpoints['/api/summary']['steps'])
                again = json.load(urlopen(url + '/api/timings'))
                self.assertNotIn('/api/timings', again['endpoints'])
                self.assertEqual(endpoints['/api/summary']['count'], 1)  # timings 自身不入窗
                with urlopen(url + '/api/timings?series=1') as response:
                    raw = json.load(response)
                self.assertIn('/api/summary', raw['endpoints'])
                samples = raw['endpoints']['/api/summary']['samples']
                self.assertEqual(len(samples), 1)
                self.assertEqual(len(samples[0]), 2)  # [时间戳, 耗时ms]
                self.assertIn('steps', raw['endpoints']['/api/notes/:id'])
                self.assertNotIn('/api/timings', raw['endpoints'])
                with urlopen(url + '/perf') as response:
                    self.assertIn('各步骤耗时统计', response.read().decode('utf-8'))
                    self.assertEqual(response.headers['Content-Type'], 'text/html; charset=utf-8')
                with urlopen(url + '/perf_charts.js') as response:
                    self.assertIn('/api/timings?series=1', response.read().decode('utf-8'))
            finally:
                server.shutdown()
                server.server_close()
                worker.join(timeout=3)
