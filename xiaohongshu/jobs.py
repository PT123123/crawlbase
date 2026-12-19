"""独立采集进程与 SQLite 控制信箱；暂停/停止在安全检查点协作执行。"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

from harvest.config import load_config
from harvest.safety import Limits, Safety
from . import perf
from .database import Database
from .policy import InteractiveSafety

ACTIVE = ('queued', 'running', 'pausing', 'paused', 'stopping')
REPO = Path(__file__).resolve().parent.parent


class JobError(ValueError):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


class JobStopped(Exception):
    pass


def alive(pid):
    if not pid:
        return False
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class Jobs:
    def __init__(self, database):
        self.store = Database(database)
        with self.store.connect() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS jobs (
              id TEXT PRIMARY KEY, action TEXT, params_json TEXT, status TEXT,
              desired TEXT, pid INTEGER, created_at REAL, updated_at REAL,
              phase TEXT, progress_json TEXT, error TEXT, run_id TEXT);
            CREATE UNIQUE INDEX IF NOT EXISTS one_active_job ON jobs((1))
              WHERE status IN ('queued','running','pausing','paused','stopping');
            CREATE TABLE IF NOT EXISTS job_logs (
              id INTEGER PRIMARY KEY, job_id TEXT REFERENCES jobs(id), at REAL, message TEXT);
            ''')
        self.children = []

    def _row(self, row):
        if row is None:
            return None
        d = dict(row)
        d['params'] = json.loads(d.pop('params_json'))
        d['progress'] = json.loads(d.pop('progress_json') or '{}')
        return d

    def get(self, job_id):
        with self.store.connect() as db:
            return self._row(db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone())

    def reap(self):
        self.children[:] = [p for p in self.children if p.poll() is None]
        with self.store.connect() as db:
            for r in db.execute("SELECT * FROM jobs WHERE status IN ('queued','running','pausing','paused','stopping')").fetchall():
                expired = (r['pid'] and not alive(r['pid'])) or (not r['pid'] and time.time() - r['created_at'] > 30)
                if expired:
                    db.execute("UPDATE jobs SET status='interrupted',phase='采集进程已退出',error='进程退出，已保存的证据仍在数据库中',updated_at=? WHERE id=?", (time.time(), r['id']))

    def gate(self):
        from .client import STATE_ID
        with perf.span('config'):
            cfg = load_config()
        with perf.span('state'):
            safety = InteractiveSafety(Limits.from_dict(cfg.limits), cfg.state_dir)
            state = safety.load(STATE_ID)
            allowed, reason = safety.should_run(state)
            eligible = state.cooling_until or 0
            for feed in cfg.feeds:
                if feed.platform != 'xiaohongshu':
                    continue
                other = safety.load(feed.id)
                limits = Limits.from_dict(cfg.limits_for(feed))
                if other.is_cooling(time.time()) or other.is_suspended(time.time(), limits.max_blocks_per_day):
                    allowed, reason = False, f'{feed.id} 冷却或停机'
                    eligible = max(eligible, other.cooling_until or 0)
        if (cfg.state_dir / '.run.lock').exists():
            allowed, reason = False, 'harvest 或其他采集正在运行'
        return {'allowed': allowed, 'reason': reason, 'next_eligible_at': eligible if eligible > time.time() else None,
                'mode': 'interactive', 'daily_cap': None, 'runs_today': state.runs_today(time.time()),
                'needs_login': state.needs_login, 'last_status': state.last_status}

    def status(self):
        with perf.span('reap'):
            self.reap()
        with perf.span('db'):
            with self.store.connect() as db:
                row = db.execute('SELECT * FROM jobs ORDER BY created_at DESC LIMIT 1').fetchone()
                job = self._row(row)
                logs = [dict(r) for r in db.execute('SELECT at,message FROM job_logs WHERE job_id=? ORDER BY id DESC LIMIT 50', (job['id'],))][::-1] if job else []
        with perf.span('gate'):
            gate = self.gate()
        return {'job': job, 'logs': logs, 'gate': gate, 'server_time': time.time()}

    def create(self, action, params, preflight=True):
        if action not in ('research', 'search', 'note', 'check', 'login'):
            raise JobError('不支持的采集动作', 400)
        if not isinstance(params, dict):
            raise JobError('采集参数必须是对象', 400)
        clean = {}
        if action in ('research', 'search', 'note'):
            query = params.get('query', '')
            if not isinstance(query, str) or not query.strip() or len(query) > 1000:
                raise JobError('请填写有效关键词或笔记链接', 400)
            clean['query'] = query.strip()
            from .relevance import DEFAULT_GOAL, project_files
            project_goal, _ = project_files(self.store.path)
            goal = params['goal'] if 'goal' in params else (project_goal or DEFAULT_GOAL)
            if not isinstance(goal, str) or not goal.strip() or len(goal) > 2000:
                raise JobError('请填写 1..2000 字的研究目标', 400)
            clean['goal'] = goal.strip()
            continuous = params.get('continuous', False)
            if type(continuous) is not bool or (continuous and action != 'research'):
                raise JobError('持续采集仅支持搜索正文与评论模式', 400)
            clean['continuous'] = continuous
            queries = params.get('queries', [clean['query']])
            if not isinstance(queries, list) or not 1 <= len(queries) <= 20 or any(not isinstance(q, str) or not q.strip() or len(q) > 200 for q in queries):
                raise JobError('关键词队列需要 1..20 个有效关键词', 400)
            clean['queries'] = [q.strip() for q in queries]
            for key, low, high, default in [('notes', 1, 5, 5), ('comments', 1, 50, 20),
                                           ('scrolls', 0, 3, 2), ('expand_replies', 0, 5, 3)]:
                value = params.get(key, default)
                if type(value) is not int or not low <= value <= high:
                    raise JobError(f'{key} 需要在 {low}..{high} 之间', 400)
                clean[key] = value
            if action == 'note':
                from .client import note_url
                try:
                    note_url(clean['query'])
                except ValueError as exc:
                    raise JobError(str(exc), 400) from exc
        if preflight and action in ('research', 'search', 'note'):
            gate = self.gate()
            if not gate['allowed']:
                raise JobError(gate['reason'])
        self.reap()
        job_id, now = uuid4().hex, time.time()
        try:
            with self.store.connect() as db:
                db.execute('INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                           (job_id, action, json.dumps(clean, ensure_ascii=False), 'queued', 'run', None,
                            now, now, '等待采集进程启动', '{}', None, None))
                if clean:
                    note = '' if continuous or len(clean['queries']) == 1 else '（非持续采集只用第一个）'
                    db.execute('INSERT INTO job_logs(job_id,at,message) VALUES (?,?,?)',
                               (job_id, now, f'任务已创建：关键词「{clean["query"]}」· 队列 {len(clean["queries"])} 个：'
                                             f'{" / ".join(clean["queries"])}{note}'))
        except sqlite3.IntegrityError as exc:
            raise JobError('已有采集任务在运行或暂停中，请先停止或继续该任务') from exc
        return self.get(job_id)

    def update_queries(self, job_id, queries):
        if not isinstance(queries, list) or not 1 <= len(queries) <= 20 \
                or any(not isinstance(q, str) or not q.strip() or len(q) > 200 for q in queries):
            raise JobError('关键词队列需要 1..20 个有效关键词', 400)
        cleaned = []
        for q in queries:
            if q.strip() not in cleaned:
                cleaned.append(q.strip())
        now = time.time()
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT status,params_json FROM jobs WHERE id=?', (job_id,)).fetchone()
            if row is None:
                raise JobError('任务不存在', 404)
            if row['status'] not in ACTIVE:
                raise JobError('任务已结束，关键词队列不再修改')
            params = json.loads(row['params_json'])
            params['queries'] = cleaned
            db.execute('UPDATE jobs SET params_json=?,updated_at=? WHERE id=?',
                       (json.dumps(params, ensure_ascii=False), now, job_id))
            db.execute('INSERT INTO job_logs(job_id,at,message) VALUES (?,?,?)',
                       (job_id, now, f'关键词队列已更新（{len(cleaned)} 个）：{" / ".join(cleaned)}'))
        return self.get(job_id)

    def start(self, action, params, *, paused=False):
        job = self.create(action, params)
        if paused:
            self.command(job['id'], 'pause')
        argv = [sys.executable, '-m', 'xiaohongshu', '--db', str(self.store.path), action]
        if action in ('research', 'search', 'note'):
            argv.append(job['params']['query'])
            if job['params'].get('continuous'):
                argv.append('--continuous')
            for key in ('notes', 'comments', 'scrolls', 'expand_replies'):
                argv += ['--' + key.replace('_', '-'), str(job['params'][key])]
        argv += ['--job-id', job['id']]
        try:
            logfile = self.store.path.parent / f'job-{job["id"]}.log'
            with logfile.open('ab') as log:
                proc = subprocess.Popen(argv, cwd=REPO, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            self.children.append(proc)
        except Exception as exc:
            self.finish(job['id'], 'failed', str(exc))
            raise
        return self.get(job['id'])

    def command(self, job_id, command):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
            if row is None:
                raise JobError('任务不存在', 404)
            transitions = {'pause': ({'queued','running'}, 'pausing', 'pause'),
                           'resume': ({'paused','pausing'}, 'running', 'run'),
                           'stop': (set(ACTIVE), 'stopping', 'stop')}
            if command not in transitions:
                raise JobError('不支持的控制动作', 400)
            valid, status, desired = transitions[command]
            if row['status'] not in valid:
                raise JobError('当前状态不支持该操作')
            if command == 'resume' and row['status'] == 'paused':
                status = 'paused'  # 由采集进程确认恢复后再转 running。
            db.execute('UPDATE jobs SET status=?,desired=?,updated_at=? WHERE id=?', (status, desired, time.time(), job_id))
            db.execute('INSERT INTO job_logs(job_id,at,message) VALUES (?,?,?)',
                       (job_id,time.time(),{'pause':'已请求暂停','resume':'已请求继续','stop':'已请求停止'}[command]))
        return self.get(job_id)

    def finish(self, job_id, status, error=None):
        with self.store.connect() as db:
            row = db.execute('SELECT action,progress_json FROM jobs WHERE id=?', (job_id,)).fetchone()
            phase = {'completed':'采集完成','stopped':'已停止，已保存数据','failed':'采集失败','blocked':'采集受限','needs_login':'请在浏览器完成登录'}.get(status,status)
            if status == 'completed' and row and row['action'] in ('check','login'):
                phase = '登录检查完成：已登录' if json.loads(row['progress_json'] or '{}').get('logged_in') else '登录检查完成'
            db.execute('UPDATE jobs SET status=?,phase=?,error=?,updated_at=? WHERE id=?',
                       (status, phase, error, time.time(), job_id))
            db.execute('INSERT INTO job_logs(job_id,at,message) VALUES (?,?,?)', (job_id,time.time(),phase+(f'：{error}' if error else '')))


class JobControl:
    def __init__(self, jobs, job_id):
        self.jobs, self.id = jobs, job_id
        self.last_heartbeat = 0
        with jobs.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
            if row is None or row['status'] not in ACTIVE or row['pid']:
                raise JobError('任务已被认领或已结束')
            db.execute('UPDATE jobs SET pid=?,status=CASE WHEN desired="run" THEN "running" ELSE status END,updated_at=? WHERE id=?',
                       (os.getpid(), time.time(), job_id))

    def log(self, text):
        with self.jobs.store.connect() as db:
            db.execute('INSERT INTO job_logs(job_id,at,message) VALUES (?,?,?)', (self.id, time.time(), str(text)[:1000]))

    def progress(self, phase=None, **values):
        with self.jobs.store.connect() as db:
            row = db.execute('SELECT progress_json,phase FROM jobs WHERE id=?', (self.id,)).fetchone()
            progress = json.loads(row['progress_json'] or '{}')
            progress.update(values)
            db.execute('UPDATE jobs SET phase=?,progress_json=?,updated_at=?,run_id=COALESCE(?,run_id) WHERE id=?',
                       (phase or row['phase'], json.dumps(progress, ensure_ascii=False), time.time(), values.get('run_id'), self.id))

    def checkpoint(self):
        while True:
            with self.jobs.store.connect() as db:
                row = db.execute('SELECT desired,status FROM jobs WHERE id=?', (self.id,)).fetchone()
                desired = row['desired']
                now = time.time()
                if desired == 'stop':
                    raise JobStopped('用户停止采集')
                if desired == 'pause':
                    if row['status'] != 'paused':
                        db.execute('INSERT INTO job_logs(job_id,at,message) VALUES (?,?,?)', (self.id,now,'采集进程已确认暂停'))
                    db.execute("UPDATE jobs SET status='paused',updated_at=? WHERE id=?", (now, self.id))
                elif row['status'] in ('paused', 'pausing'):
                    db.execute('INSERT INTO job_logs(job_id,at,message) VALUES (?,?,?)', (self.id,now,'采集进程已确认继续'))
                    db.execute("UPDATE jobs SET status='running',updated_at=? WHERE id=?", (now, self.id))
                elif now - self.last_heartbeat >= 1:
                    db.execute('UPDATE jobs SET updated_at=? WHERE id=?', (now, self.id))
                    self.last_heartbeat = now
            if desired != 'pause':
                return
            time.sleep(0.25)

    def sleep(self, seconds):
        # 暂停期间不消耗剩余停顿，恢复后仍保留自然请求间隔。
        remaining = seconds
        while remaining > 0:
            self.checkpoint()
            step = min(0.25, remaining)
            time.sleep(step)
            remaining -= step
