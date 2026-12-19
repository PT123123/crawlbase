"""本机证据库与采集控制台；浏览查询和受限采集控制分开处理。"""
import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from .database import Database, DEFAULT_DB
from .jobs import Jobs, JobError
from . import perf

WEB = Path(__file__).resolve().parent / 'web'
STATIC_FILES = {'/': ('index.html', 'text/html; charset=utf-8'),
                '/app.js': ('app.js', 'text/javascript; charset=utf-8'),
                '/control.js': ('control.js', 'text/javascript; charset=utf-8'),
                '/perf.js': ('perf.js', 'text/javascript; charset=utf-8'),
                '/perf': ('perf.html', 'text/html; charset=utf-8'),
                '/perf_charts.js': ('perf_charts.js', 'text/javascript; charset=utf-8'),
                '/style.css': ('style.css', 'text/css; charset=utf-8')}


def route_label(path):
    # 入窗的接口标签；None 表示不记录（统计接口自身、未知路径）。
    if path == '/api/timings':
        return None
    if path.startswith('/api/notes/'):
        return '/api/notes/:id'
    if path in STATIC_FILES or path in {'/api/control-session', '/api/jobs/status', '/api/summary',
                                        '/api/relevance', '/api/notes', '/api/runs',
                                        '/api/jobs/start', '/api/jobs/pause', '/api/jobs/resume', '/api/jobs/stop',
                                        '/api/jobs/queries'}:
        return path
    return None


def make_server(database=DEFAULT_DB, port=8766, jobs=None):
    store = Database(database)
    jobs = jobs or Jobs(database)
    control_token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            path = urlsplit(self.path)
            params = parse_qs(path.query)
            perf.begin(route_label(path.path))
            try:
                if path.path == '/api/control-session':
                    return self.reply({'token': control_token})
                if path.path == '/api/jobs/status':
                    return self.reply(jobs.status())
                if path.path == '/api/summary':
                    return self.reply(store.summary())
                if path.path == '/api/relevance':
                    return self.reply(store.relevance_recent())
                if path.path == '/api/notes':
                    limit = min(200, max(1, int(params.get('limit', ['100'])[0])))
                    offset = max(0, int(params.get('offset', ['0'])[0]))
                    return self.reply(store.notes(params.get('q', [''])[0], limit, offset))
                if path.path.startswith('/api/notes/'):
                    data = store.note(unquote(path.path[len('/api/notes/'):]))
                    return self.reply(data or {'error': '笔记不存在'}, 200 if data else 404)
                if path.path == '/api/runs':
                    return self.reply(store.runs())
                if path.path == '/api/timings':
                    return self.reply(perf.series() if 'series' in params else perf.snapshot())
                if path.path in STATIC_FILES:
                    filename, mime = STATIC_FILES[path.path]
                    with perf.span('read_file'):
                        body = (WEB / filename).read_bytes()
                    return self.send_bytes(body, mime)
                return self.reply({'error': '不存在'}, 404)
            except ValueError as exc:
                return self.reply({'error': str(exc)}, 400)
            except Exception:
                return self.reply({'error': '数据库读取失败，请检查服务日志'}, 500)

        def do_POST(self):
            path = urlsplit(self.path).path
            actions = {'/api/jobs/start', '/api/jobs/pause', '/api/jobs/resume', '/api/jobs/stop', '/api/jobs/queries'}
            perf.begin(route_label(path))
            if path not in actions:
                return self.reply({'error':'不存在'}, 404)
            host = self.headers.get('Host', '')
            allowed = {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}
            origin = self.headers.get('Origin')
            token = self.headers.get('X-Control-Token', '')
            with perf.span('auth'):
                if host not in allowed or (origin and origin != 'http://' + host) or not secrets.compare_digest(token, control_token):
                    return self.reply({'error':'控制请求未通过本机页面校验，请刷新页面'}, 403)
            if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                return self.reply({'error':'需要 JSON 请求'}, 400)
            try:
                with perf.span('body'):
                    length = int(self.headers.get('Content-Length', '0'))
                    if not 0 < length <= 8192:
                        return self.reply({'error':'请求大小无效'}, 400)
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict):
                        raise ValueError('请求必须是 JSON 对象')
                with perf.span('jobs'):
                    if path == '/api/jobs/start':
                        job = jobs.start(body.get('action', 'research'), body.get('params', {}))
                    elif path == '/api/jobs/queries':
                        job = jobs.update_queries(body.get('job_id'), body.get('queries'))
                    else:
                        job = jobs.command(body.get('job_id'), path.rsplit('/',1)[-1])
                return self.reply({'job':job}, 202)
            except JobError as exc:
                return self.reply({'error':str(exc)}, exc.status)
            except (ValueError, TypeError) as exc:
                return self.reply({'error':str(exc)}, 400)
            except Exception:
                return self.reply({'error':'采集控制失败，请检查服务日志'}, 500)

        def reply(self, value, status=200):
            return self.send_bytes(json.dumps(value, ensure_ascii=False).encode('utf-8'), 'application/json; charset=utf-8', status)

        def send_bytes(self, body, mime, status=200):
            perf.set_bytes(len(body))
            perf.set_status(status)
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(body)
            perf.finish()

    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


def serve(database=DEFAULT_DB, port=8766):
    server = make_server(database, port)
    print(json.dumps({'protocol': 'xiaohongshu/1', 'action': 'serve', 'ok': True,
                      'data': {'url': f'http://127.0.0.1:{server.server_port}', 'database': str(Path(database).resolve())}}, ensure_ascii=False), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
